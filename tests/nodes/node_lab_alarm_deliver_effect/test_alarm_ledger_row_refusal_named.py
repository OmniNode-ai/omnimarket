# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused ledger row is named in the run log and lands on a later run (OMN-23906).

The ledger host keeps the rows it took under a request id and refuses the same id with different rows. An append whose
receipt never arrived is therefore resent byte for byte: a row re-stamped with the time of the retry was refused on
every later run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryStep,
    ModelAlarmDelivery,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    LedgerAppendError,
)

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_OWNED = "example_condition"
_START = datetime(2026, 11, 12, 6, 0, tzinfo=UTC)


class _HostLedger:
    """Keeps the rows under a request id, as the ledger host does; the first receipt of each id is lost."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}

    def append(self, *, request_id: str, row: str) -> str:
        if request_id not in self.held:
            self.held[request_id] = row
            raise LedgerAppendError("no receipt within 60s")
        if self.held[request_id] != row:
            raise LedgerAppendError(
                f"request id {request_id} already belongs to different rows or principal"
            )
        return "duplicate"


def test_alarm_ledger_row_refusal_named_friction_and_owner_rows_land_on_a_later_run() -> (
    None
):
    now = [_START]
    ledger, state = _HostLedger(), InMemoryDeliveryState()
    handler = HandlerLabAlarmDeliver(
        overlay=ModelDeliveryOverlay.model_validate(
            yaml.safe_load((_NODE / "overlay.example.yaml").read_text("utf-8"))
        ),
        channel=InMemoryAlarmChannel(),
        ledger=ledger,
        state=state,
        clock=lambda: now[0],
    )
    request = ModelLabAlarmDeliveryRequest(
        correlation_id="c-1",
        condition=_OWNED,
        outcome=EnumDeliveryCondition.ALARM,
        alarms=(ModelLabAlarm(condition=_OWNED, subject="group-a", detail="lag grew"),),
        evidence="2 groups read",
    )

    [first] = handler.handle(request).deliveries
    assert first.ledger is EnumDeliveryStep.FAILED
    assert first.owner is EnumDeliveryStep.FAILED

    now[0] = _START + timedelta(minutes=10)
    [later] = handler.handle(request).deliveries

    assert later.ledger is EnumDeliveryStep.DUPLICATE, later.failure
    assert later.owner is EnumDeliveryStep.DUPLICATE, later.failure
    assert state.state["ledger_pending"] == {}
    assert "owner_pending" not in state.state


def test_alarm_ledger_row_refusal_named_on_the_delivery_line() -> None:
    delivery = ModelAlarmDelivery(
        key="failed_jobs:ns/job",
        channel=EnumDeliveryStep.NOT_DUE,
        ledger=EnumDeliveryStep.FAILED,
        failure="ledger: ledger refused:\nrequest id x already belongs to different rows",
    )
    assert delivery.line() == (
        "failed_jobs:ns/job channel=not-due ledger=failed "
        "failure=ledger: ledger refused: request id x already belongs to different rows"
    )


def test_alarm_ledger_row_refusal_named_line_says_nothing_more_without_one() -> None:
    delivery = ModelAlarmDelivery(
        key="failed_jobs:ns/job",
        channel=EnumDeliveryStep.SUPPRESSED,
        ledger=EnumDeliveryStep.NOT_DUE,
    )
    assert delivery.line() == "failed_jobs:ns/job channel=suppressed ledger=not-due"


def test_alarm_ledger_row_refusal_named_by_every_alarm_that_prints_a_delivery() -> None:
    handlers = _NODE.parent / "node_lab_alarm" / "handlers"
    by_hand = [
        path.name
        for path in sorted(handlers.glob("handler_*.py"))
        if "ledger={d.ledger.value}" in path.read_text("utf-8")
    ]
    assert by_hand == [], "these build the DELIVERY line by hand and drop the refusal"
