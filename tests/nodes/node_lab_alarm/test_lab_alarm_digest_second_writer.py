# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second writer of the alarm digest on one day is accepted or answers already-written, whatever its queue depth."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    load_alarm_severity_table,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_alarm_digest import (
    HandlerAlarmDigest,
)
from omnimarket.nodes.node_lab_alarm.models.model_alarm_severity import (
    EnumAlarmDigestOutcome,
    ModelAlarmDigestCommand,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import LedgerAppendError

pytestmark = pytest.mark.unit

_DELIVER = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)


class _Depth:
    def __init__(self, queued: int | None) -> None:
        self._queued = queued

    def queued(self) -> int | None:
        return self._queued


class _StrictLedger:
    """The ledger host's rule: one request id, one set of bytes; the same bytes again answer duplicate."""

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}

    def append(self, *, request_id: str, row: str) -> str:
        if request_id in self.seen:
            if self.seen[request_id] != row:
                raise LedgerAppendError(
                    f"request id {request_id} already belongs to different rows or principal"
                )
            return "duplicate"
        self.seen[request_id] = row
        return "accepted"


def _writer(ledger: _StrictLedger, queued: int | None) -> HandlerAlarmDigest:
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load((_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8"))
    )
    return HandlerAlarmDigest(
        table=load_alarm_severity_table(),
        channel=InMemoryAlarmChannel(),
        ledger=ledger,
        digest=InMemoryDeliveryState(),
        capture_depth=_Depth(queued),
        lane=overlay.ledger.lane,
        actor=overlay.ledger.actor,
        request_namespace=overlay.ledger.request_namespace,
        clock=lambda: datetime(2026, 11, 17, 7, 31, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    "second_depth", [10, 9699, None], ids=["same", "other", "unread"]
)
def test_digest_second_writer_on_the_same_day_is_not_refused(
    second_depth: int | None,
) -> None:
    ledger = _StrictLedger()
    first = _writer(ledger, 10).handle(ModelAlarmDigestCommand(correlation_id="w1"))
    second = _writer(ledger, second_depth).handle(
        ModelAlarmDigestCommand(correlation_id="w2")
    )
    assert first.status_row == "accepted"
    assert second.status_row in {"accepted", "duplicate"}
    assert second.outcome is not EnumAlarmDigestOutcome.FAILED


def _writer_as(
    ledger: _StrictLedger, *, queued: int | None, lane: str, actor: str
) -> HandlerAlarmDigest:
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load((_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8"))
    )
    return HandlerAlarmDigest(
        table=load_alarm_severity_table(),
        channel=InMemoryAlarmChannel(),
        ledger=ledger,
        digest=InMemoryDeliveryState(),
        capture_depth=_Depth(queued),
        lane=lane,
        actor=actor,
        request_namespace=overlay.ledger.request_namespace,
        clock=lambda: datetime(2026, 12, 21, 7, 31, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("lane", "actor"),
    [("other-lane", "launchd:other"), ("lab-alarm", "node:other-writer")],
    ids=["launchd-writer", "node-writer"],
)
def test_digest_rerun_with_other_row_bytes_at_the_same_depth_is_not_refused(
    lane: str, actor: str
) -> None:
    """OMN-28134: the id is keyed on the row's bytes, so the same day and depth with other bytes is a new row."""
    ledger = _StrictLedger()
    overlay = ModelDeliveryOverlay.model_validate(
        yaml.safe_load((_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8"))
    )
    first = _writer_as(
        ledger, queued=10, lane=overlay.ledger.lane, actor=overlay.ledger.actor
    ).handle(ModelAlarmDigestCommand(correlation_id="w1"))
    second = _writer_as(ledger, queued=10, lane=lane, actor=actor).handle(
        ModelAlarmDigestCommand(correlation_id="w2")
    )
    assert first.status_row == "accepted"
    assert second.status_row == "accepted"
    assert second.outcome is not EnumAlarmDigestOutcome.FAILED
    assert second.status_request_id != first.status_request_id


def test_digest_rerun_with_the_same_row_bytes_answers_duplicate_under_one_request_id() -> (
    None
):
    ledger = _StrictLedger()
    first = _writer(ledger, 10).handle(ModelAlarmDigestCommand(correlation_id="w1"))
    second = _writer(ledger, 10).handle(ModelAlarmDigestCommand(correlation_id="w2"))
    assert first.status_row == "accepted"
    assert second.status_row == "duplicate"
    assert second.status_request_id == first.status_request_id


def test_digest_request_id_follows_the_row_bytes_and_the_day() -> None:
    """Two rows with different bytes never share an id; the same bytes on another day do not either."""
    ledger = _StrictLedger()
    first = _writer(ledger, 10).handle(ModelAlarmDigestCommand(correlation_id="w1"))
    other_depth = _writer(ledger, 11).handle(
        ModelAlarmDigestCommand(correlation_id="w2")
    )
    unread = _writer(ledger, None).handle(ModelAlarmDigestCommand(correlation_id="w3"))
    ids = {
        first.status_request_id,
        other_depth.status_request_id,
        unread.status_request_id,
    }
    assert len(ids) == 3
    assert set(ledger.seen) == ids
