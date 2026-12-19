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
