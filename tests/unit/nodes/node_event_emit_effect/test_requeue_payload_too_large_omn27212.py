# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Quarantined payload_too_large records are requeued when the adapter's max_request_size grows (OMN-27212).

A record quarantined for being too large is not permanently dropped. When the
adapter's max_request_size is raised to accommodate the record, the drain
requeues it and publishes successfully. If the limit remains too small the
record stays quarantined. Each drain also writes an alarm file tracking the
cumulative count of payload_too_large quarantines.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from aiokafka.errors import MessageSizeTooLargeError

from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    JsonType,
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.model_quarantine_reason import (
    ModelQuarantineReason,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import (
    SpoolOutbox,
    SpoolRecord,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    EnumDurabilityTier,
)

pytestmark = pytest.mark.unit

_GOOD = "onex.evt.omniclaude.session-started.v1"
_BIG = "onex.evt.omniclaude.tool-executed.v1"


class _FakeAdapter:
    """Records published topics; refuses oversized payloads via max_request_size."""

    def __init__(self, max_request_size: int = 10_000_000) -> None:
        self.max_request_size = max_request_size
        self.published: list[str] = []

    def publish(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None = None,
        correlation_id: str | None = None,
        content_event_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        if len(json.dumps(payload)) > self.max_request_size:
            raise RuntimeError("publish failed") from MessageSizeTooLargeError()
        self.published.append(topic)


def _spool_one(spool: SpoolOutbox, topic: str, event_id: str, blob: int = 0) -> Path:
    outcome = spool.append(
        SpoolRecord(
            event_id=event_id,
            event_type="tool.executed",
            topic=topic,
            tier=EnumDurabilityTier.TELEMETRY,
            payload={"session_id": "s", "blob": "x" * blob},
            partition_key="s",
            correlation_id=None,
            queued_at=datetime.now(UTC),
        )
    )
    assert outcome.spool_file is not None
    return outcome.spool_file.path


def test_quarantined_oversized_record_is_requeued_when_adapter_limit_grows(
    tmp_path: Path,
) -> None:
    """A payload_too_large quarantine is moved back to pending and published
    once the adapter reports a max_request_size large enough for the record."""
    spool = SpoolOutbox(tmp_path / "spool")
    big = _spool_one(spool, _BIG, "big-1", blob=5000)

    # Pre-quarantine the record with a payload_too_large reason.
    spool.quarantine(
        big,
        ModelQuarantineReason(
            reason_code="payload_too_large",
            detail="over the producer limit",
            event_id="big-1",
            event_type="tool.executed",
            topic=_BIG,
            quarantined_at=datetime.now(UTC),
            queued_at=spool.read(big).queued_at,
        ),
    )
    assert spool.quarantined_count() == 1

    # Adapter now has a large enough limit to accept the record.
    adapter = _FakeAdapter(max_request_size=10_000_000)
    handler = HandlerEventEmitEffect(spool=spool, publish_adapter=adapter)
    result = handler.handle(
        ModelEmitRequest(event_type="session.started", payload={"session_id": "c"})
    )

    assert result.requeued_count == 1
    assert _BIG in adapter.published
    assert spool.quarantined_count() == 0


def test_oversized_record_stays_quarantined_when_limit_too_small(
    tmp_path: Path,
) -> None:
    """With max_request_size=1000 and a 5000-byte record the quarantine holds."""
    spool = SpoolOutbox(tmp_path / "spool")
    big = _spool_one(spool, _BIG, "big-1", blob=5000)

    # Pre-quarantine the record.
    spool.quarantine(
        big,
        ModelQuarantineReason(
            reason_code="payload_too_large",
            detail="over the producer limit",
            event_id="big-1",
            event_type="tool.executed",
            topic=_BIG,
            quarantined_at=datetime.now(UTC),
            queued_at=spool.read(big).queued_at,
        ),
    )

    # Adapter limit is too small to accept the record.
    adapter = _FakeAdapter(max_request_size=1000)
    handler = HandlerEventEmitEffect(spool=spool, publish_adapter=adapter)
    result = handler.handle(
        ModelEmitRequest(event_type="session.started", payload={"session_id": "c"})
    )

    assert result.requeued_count == 0
    assert spool.quarantined_count() == 1


def test_drain_writes_payload_too_large_alarm_file(tmp_path: Path) -> None:
    """After a drain that quarantines an oversized record, the alarm file
    alarms/payload_too_large.alarm.json holds the cumulative count."""
    spool = SpoolOutbox(tmp_path / "spool")
    _spool_one(spool, _BIG, "big-1", blob=5000)
    _spool_one(spool, _GOOD, "good-1")

    adapter = _FakeAdapter(max_request_size=1000)
    handler = HandlerEventEmitEffect(spool=spool, publish_adapter=adapter)
    handler.handle(
        ModelEmitRequest(event_type="session.started", payload={"session_id": "c"})
    )

    alarm_path = spool.spool_dir / "alarms" / "payload_too_large.alarm.json"
    assert alarm_path.exists(), "alarm file must be written after quarantine"
    alarm_data = json.loads(alarm_path.read_text())
    assert alarm_data["count"] == 1
    assert isinstance(alarm_data["count"], int)
