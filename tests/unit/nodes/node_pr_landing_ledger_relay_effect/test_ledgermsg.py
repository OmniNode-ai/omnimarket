# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing ledger relay node (OMN-27687), against the controller ticks the ticket records."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml

from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
    ProtocolTopicLog,
)
from omnimarket.nodes.node_pr_landing_ledger_relay_effect.handlers.handler_pr_landing_ledger_relay import (
    HandlerPrLandingLedgerRelay,
    load_relay_settings,
)
from omnimarket.nodes.node_pr_landing_ledger_relay_effect.models.model_ledger_relay import (
    EnumRelayMode,
    ModelRelayEscalation,
    ModelRelayPark,
    ModelRelayRequest,
    ModelRelayResult,
    ModelRelaySettings,
)
from omnimarket.nodes.node_pr_landing_ledger_relay_effect.protocols.protocol_ledger_relay import (
    ProtocolLandingLedgerAppender,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
NODE = REPO / "src/omnimarket/nodes/node_pr_landing_ledger_relay_effect"
TICKS = REPO / "tests/fixtures/landing_act_inventory/ledgermsg_ticks.json"
COMMAND_TOPIC = "onex.cmd.omnimarket.pr-landing-ledger-relay-requested.v1"
HEAD = "a" * 40
NOW = "2026-12-14T06:00:00Z"
EVIDENCE_TOPIC = load_relay_settings().evidence_topic


class _Ledger:
    """Records each append; refuses every row when ``refuse`` is set."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.refuse = refuse
        self.requests: list[ModelWorkLedgerAppendRequest] = []

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        self.requests.append(request)
        if self.refuse:
            raise RuntimeError("the ledger bus is closed")
        return ModelWorkLedgerAppendReceipt.model_construct(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus.ACCEPTED,
        )


class _Container:
    def __init__(self, ledger: _Ledger, log: InMemoryTopicLog) -> None:
        self._services: dict[Any, Any] = {
            ProtocolLandingLedgerAppender: ledger,
            ProtocolTopicLog: log,
            ModelRelaySettings: load_relay_settings(),
        }

    def get_service(self, key: Any) -> Any:
        return self._services[key]


def _node(
    ledger: _Ledger | None = None, log: InMemoryTopicLog | None = None
) -> tuple[HandlerPrLandingLedgerRelay, _Ledger, InMemoryTopicLog]:
    ledger = ledger or _Ledger()
    log = log or InMemoryTopicLog()
    container: Any = _Container(ledger, log)
    return HandlerPrLandingLedgerRelay(container), ledger, log


def _handoff_rows(pr: str) -> tuple[str, ...]:
    return (
        "2026-12-14T05:00:00Z | CLAIM | lane=worker-1 | parent=orchestrator-a1 | x",
        f"2026-12-14T05:30:00Z | MSG | from=worker-1 | to=landing-controller | pr=OmniNode-ai/{pr} | head={HEAD} | x",
    )


def _request(**fields: Any) -> ModelRelayRequest:
    return ModelRelayRequest(
        correlation_id=uuid4(), now=NOW, mode=EnumRelayMode.ACT, **fields
    )


def _request_for(tick: dict[str, Any]) -> ModelRelayRequest:
    pr = f"omnimarket#{tick['tick']}"
    if tick["kind"] == "parent_msg":
        return _request(
            merge_outcomes=(
                {
                    "kind": "merge",
                    "outcome": "deferred",
                    "subject": pr,
                    "head_sha": HEAD,
                    "detail": "OMN-1: CRITERIA_DRIFT: AC2 added",
                },
            ),
            ledger_rows=_handoff_rows(pr),
        )
    stage = "request" if tick["kind"] == "escalation_lane_requested" else "report"
    return _request(
        escalations=(
            ModelRelayEscalation(
                stage=stage, short=pr, pr=pr, head=HEAD, reason="work | elsewhere"
            ),
        )
    )


async def test_ledgermsg_recorded_ticks_produce_the_controller_rows() -> None:
    recorded = json.loads(TICKS.read_text(encoding="utf-8"))["rows"]
    assert len(recorded) == 8
    for tick in recorded:
        node, ledger, _ = _node(_Ledger(refuse=tick["outcome"] == "failed"))
        result: ModelRelayResult = await node.handle(_request_for(tick))
        assert [(o.kind, o.outcome) for o in result.outcomes] == [
            (tick["kind"], tick["outcome"])
        ], tick
        (sent,) = ledger.requests
        cells = sent.rows.split(" | ")
        assert cells[1] == "MSG", tick
        assert "from=landing-controller" in cells
        assert f"head={HEAD}" in cells
        assert f"id={cells[0]}-landing-controller" in cells
        assert any(c.startswith("req=") for c in cells)


async def test_ledgermsg_escalation_rows_name_the_orchestrator_and_the_gate_kind() -> (
    None
):
    node, ledger, _ = _node()
    await node.handle(
        _request(
            escalations=tuple(
                ModelRelayEscalation(
                    stage=stage,
                    short="omnimarket#1",
                    pr="omnimarket#1",
                    head=HEAD,
                    reason="a | b",
                )
                for stage in ("report", "request")
            ),
            ledger_rows=(
                "2026-12-14T05:00:00Z | CLAIM | lane=w | parent=orchestrator-old | x",
                "2026-12-14T05:10:00Z | CLAIM | lane=v | parent=orchestrator-new | x",
            ),
        )
    )
    gate, lane = (r.rows for r in ledger.requests)
    assert " | to=orchestrator-new | " in gate
    assert " | kind=gate | " in gate
    assert " | kind=lane | " in lane
    assert "a / b" in gate
    assert gate.split(" | ")[0] != lane.split(" | ")[0]


@pytest.mark.parametrize(
    "name", ["orchestrator-31d9-swarm", "orchestrator-31d9-swarm-2"]
)
async def test_ledgermsg_alarm_receiver_name_is_whole(name: str) -> None:
    node, ledger, _ = _node()
    await node.handle(
        _request(
            escalations=(
                ModelRelayEscalation(
                    stage="report",
                    short="omnimarket#1",
                    pr="omnimarket#1",
                    head=HEAD,
                    reason="stuck",
                ),
            ),
            ledger_rows=(f"2026-12-14T05:00:00Z | CLAIM | lane=w | parent={name} | x",),
        )
    )
    (sent,) = ledger.requests
    assert f" | to={name} | " in sent.rows


async def test_ledgermsg_alarm_receiver_name_from_the_request_is_whole() -> None:
    node, ledger, _ = _node()
    await node.handle(
        _request(
            orchestrator_lane="orchestrator-31d9-swarm",
            escalations=(
                ModelRelayEscalation(
                    stage="report",
                    short="omnimarket#1",
                    pr="omnimarket#1",
                    head=HEAD,
                    reason="stuck",
                ),
            ),
        )
    )
    (sent,) = ledger.requests
    assert " | to=orchestrator-31d9-swarm | " in sent.rows


async def test_ledgermsg_alarm_receiver_name_of_the_parent_note_is_whole() -> None:
    node, ledger, _ = _node()
    request = _request_for({"tick": 16465, "kind": "parent_msg"})
    rows = tuple(
        row.replace("parent=orchestrator-a1", "parent=orchestrator-31d9-swarm")
        for row in request.ledger_rows
    )
    await node.handle(request.model_copy(update={"ledger_rows": rows}))
    (sent,) = ledger.requests
    assert " | to=orchestrator-31d9-swarm | " in sent.rows


async def test_ledgermsg_parent_note_is_written_once_per_pr_head_and_gate() -> None:
    log = InMemoryTopicLog()
    tick = {"tick": 16465, "kind": "parent_msg"}
    first, first_ledger, _ = _node(log=log)
    await first.handle(_request_for(tick))
    second, second_ledger, _ = _node(log=log)
    result = await second.handle(_request_for(tick))
    assert len(first_ledger.requests) == 1
    assert second_ledger.requests == []
    assert result.outcomes == ()


async def test_ledgermsg_failed_parent_note_is_retried() -> None:
    log = InMemoryTopicLog()
    tick = {"tick": 16629, "kind": "parent_msg"}
    failing, _, _ = _node(_Ledger(refuse=True), log)
    await failing.handle(_request_for(tick))
    working, ledger, _ = _node(log=log)
    result = await working.handle(_request_for(tick))
    assert [o.outcome for o in result.outcomes] == ["written"]
    assert len(ledger.requests) == 1


async def test_ledgermsg_queue_order_deferral_tells_nobody() -> None:
    node, ledger, _ = _node()
    result = await node.handle(
        _request(
            merge_outcomes=(
                {
                    "kind": "merge",
                    "outcome": "deferred",
                    "subject": "omnimarket#1",
                    "head_sha": HEAD,
                    "detail": "strict base: waits its turn",
                },
            ),
            ledger_rows=_handoff_rows("omnimarket#1"),
        )
    )
    assert result.outcomes == ()
    assert ledger.requests == []


async def test_ledgermsg_park_evidence_is_delivered_once_and_no_message_is_sent() -> (
    None
):
    park = ModelRelayPark(
        action={
            "subject": "cause:OmniNode-ai/omnimarket:sig",
            "parked_until": "2026-12-14T07:00:00Z",
            "members": [{"pr": "OmniNode-ai/omnimarket#2"}],
            "attempts": 3,
        },
        record={"repo": "omnimarket"},
    )
    log = InMemoryTopicLog()
    node, ledger, _ = _node(log=log)
    first = await node.handle(_request(parks=(park,)))
    again = await node.handle(_request(parks=(park,)))
    assert [(o.kind, o.outcome) for o in first.outcomes] == [
        ("escalate_operator", "delivered")
    ]
    assert [o.outcome for o in again.outcomes] == ["deduped"]
    assert ledger.requests == []
    (record,) = log.records(EVIDENCE_TOPIC)
    verdict = json.loads(record.value)
    assert verdict["verdict"] == "PARKED"
    assert verdict["members"] == ["omnimarket#2"]


async def test_ledgermsg_evidence_snapshot_drops_an_ended_park() -> None:
    node, ledger, log = _node()
    await node.handle(
        _request(
            parked_causes=(
                {"key": "cause:live", "parked_until": "2026-12-14T07:00:00Z"},
                {"key": "cause:ended", "parked_until": "2026-12-14T05:00:00Z"},
                {"key": "cause:broken", "parked_until": "2026-12-14T07:00:00Z"},
            ),
            defects={"cause:broken": {"results": [], "why": "no result"}},
            stalls=({"repository": "omnimarket", "pr": "omnimarket#3"},),
        )
    )
    (record,) = log.records(EVIDENCE_TOPIC)
    verdicts = json.loads(record.value)["verdicts"]
    assert [(v["verdict"], v.get("cause", v.get("pr"))) for v in verdicts] == [
        ("PARKED", "cause:live"),
        ("CONTROLLER_DEFECT", "cause:broken"),
        ("OWNED_STALL", "omnimarket#3"),
    ]
    assert ledger.requests == []


async def test_ledgermsg_observe_mode_writes_nothing() -> None:
    node, ledger, log = _node()
    request = _request_for({"tick": 16509, "kind": "escalation_lane_requested"})
    result = await node.handle(
        request.model_copy(update={"mode": EnumRelayMode.OBSERVE})
    )
    assert [o.outcome for o in result.outcomes] == ["planned"]
    assert ledger.requests == []
    assert not log.records(EVIDENCE_TOPIC)
    assert ModelRelayRequest(correlation_id=UUID(int=1), now=NOW).mode is (
        EnumRelayMode.OBSERVE
    )


def test_ledgermsg_workflow_names_the_node_and_its_command_topic() -> None:
    """AC2 falsifier: the step is absent or names a topic the contract does not declare."""
    workflow = yaml.safe_load(
        (
            REPO / "src/omnimarket/contracts/landing_workflow/landing_workflow.v1.yaml"
        ).read_text(encoding="utf-8")
    )
    step = {s["id"]: s for s in workflow["steps"]}["ledger_relay"]
    assert step["node"] == "node_pr_landing_ledger_relay_effect"
    assert step["command_topic"] == COMMAND_TOPIC
    contract = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    assert COMMAND_TOPIC in contract["event_bus"]["subscribe_topics"]


def test_ledgermsg_inventory_rows_read_ported() -> None:
    """AC3: every covered row is ported with this node, and the node exists."""
    inventory = yaml.safe_load(
        (REPO / "docs/reference/landing_controller_act_inventory.yaml").read_text(
            encoding="utf-8"
        )
    )
    rows = {r["kind"]: r for r in inventory["rows"]}
    for kind in (
        "escalation_lane_requested",
        "escalation_gate_reported",
        "escalate_operator",
        "parent_msg",
    ):
        assert rows[kind]["status"] == "ported", kind
        assert rows[kind]["nodes"] == [NODE.name], kind
    assert (NODE / "contract.yaml").is_file()


async def test_ledgermsg_records_land_on_the_declared_event_topics() -> None:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["terminal_event"] == (
        "onex.evt.omnimarket.pr-landing-ledger-relay-completed.v1"
    )
    node, _, log = _node()
    await node.handle(_request_for({"tick": 16465, "kind": "parent_msg"}))
    await node.handle(
        _request(
            parks=(ModelRelayPark(action={"subject": "cause:x"}),),
        )
    )
    assert log.records("onex.evt.omnimarket.pr-landing-park-evidence-recorded.v1")
    assert log.records("onex.evt.omnimarket.pr-landing-parent-note-recorded.v1")


class _BootContainer:
    """The boot container of a runtime that binds none of the relay's services."""

    def get_service(self, key: Any) -> Any:
        raise LookupError(f"no service registered for {key.__name__}")


async def test_ledgermsg_boot_wiring_needs_no_service_and_a_request_does() -> None:
    container: Any = _BootContainer()
    node = HandlerPrLandingLedgerRelay(container)
    with pytest.raises(LookupError, match="no service registered"):
        await node.handle(_request())
