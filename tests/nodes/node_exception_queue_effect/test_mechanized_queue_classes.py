# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The four twice-seen classes are detected and resolved in code, and the queue's mechanize record names the lane
(OMN-27505).

The recorded rows are those of OMN-27066 (host-swapping, bus-binding-degraded, host-unreadable) and OMN-22143
(cause-ticket-unresolved), read from their fixtures. Only the control rows are new: one per class, a case no actor
resolves, which stays queued for the operator.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.bus_binding.detector import classify_block as bus_classify
from omnimarket.handlers.bus_binding.exception_actor import ActorPorts, settle_case
from omnimarket.models.model_host_pool_reading import ModelHostPoolReading
from omnimarket.models.model_host_unreadable import (
    EnumUnreadableAction,
    ModelHostUnreadableRequest,
    ModelHostUnreadableRow,
)
from omnimarket.nodes.node_cause_ticket_unresolved_effect.handler import (
    HandlerCauseTicketUnresolved,
)
from omnimarket.nodes.node_cause_ticket_unresolved_effect.handler import (
    classify_block as cause_classify,
)
from omnimarket.nodes.node_cause_ticket_unresolved_effect.models import (
    ModelCauseTicketUnresolvedRequest,
)
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_emit,
    create_handler_exception_queue,
)
from omnimarket.nodes.node_exception_queue_effect.handler import MECHANIZED_CLASSES
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionEmitRequest,
    ModelExceptionQueueRequest,
    ModelExceptionRow,
)
from omnimarket.nodes.node_host_pool_alarm_effect.container.container_host_pool_alarm_effect import (
    create_node_host_pool_alarm_effect,
)
from omnimarket.nodes.node_host_pool_alarm_effect.handler import swap_reasons
from omnimarket.nodes.node_host_pool_alarm_effect.models import (
    ModelHostPoolAlarmRequest,
)
from omnimarket.nodes.node_host_unreadable_resolve_compute.handlers.handler_host_unreadable import (
    HandlerHostUnreadable,
)
from omnimarket.nodes.node_host_unreadable_resolve_compute.handlers.handler_host_unreadable import (
    detect as unreadable_detect,
)

pytestmark = pytest.mark.unit

TESTS = Path(__file__).resolve().parents[2]
CONTROLS = {
    c["cls"]: c
    for c in json.loads(
        (
            Path(__file__).parent / "fixtures" / "mechanize_replay_controls.json"
        ).read_text()
    )["controls"]
}
SWAP = json.loads(
    (
        TESTS
        / "nodes/node_host_pool_alarm_effect/fixtures/host_swapping_rows_2026_11_20.json"
    ).read_text()
)
BUS = {
    s["name"]: s
    for s in json.loads(
        (
            TESTS
            / "nodes/node_bus_binding_reducer/fixtures/bus_binding_degraded_replay.json"
        ).read_text()
    )["shapes"]
}
UNREADABLE = json.loads(
    (
        TESTS
        / "unit/nodes/node_host_unreadable_resolve_compute/fixtures/rows_2026-11-24.json"
    ).read_text()
)
CAUSE = json.loads(
    (
        TESTS
        / "nodes/node_cause_ticket_unresolved_effect/fixtures/cause_ticket_unresolved_recorded_rows.json"
    ).read_text()
)["rows"]
CLASSES = (
    "host-swapping",
    "bus-binding-degraded",
    "host-unreadable",
    "cause-ticket-unresolved",
)
NOW = datetime(2026, 11, 20, 16, 0, tzinfo=UTC)


def _reading(row: dict[str, Any] | None = None, **cells: Any) -> ModelHostPoolReading:
    row = {k: v for k, v in (row or {}).items() if k != "at"}
    return ModelHostPoolReading(
        SWAP["host"], SWAP["lane_cap"], None, **{**row, **cells}
    )


def _tick(tmp_path: Path, reading: ModelHostPoolReading, minutes: int) -> Any:
    from datetime import timedelta

    return create_node_host_pool_alarm_effect().handle(
        ModelHostPoolAlarmRequest(
            [reading],
            NOW + timedelta(minutes=minutes),
            tmp_path / "state",
            tmp_path / "queue",
            True,
            plugin_repo="plugin-repo-a",
        )
    )


def _ports(misses: int) -> ActorPorts:
    reads = {"n": 0}

    def healthy() -> bool:
        reads["n"] += 1
        return reads["n"] > misses

    return ActorPorts(
        durable_healthy=healthy, replay_outbox=lambda: 0, sleep=lambda _s: None
    )


def _emit(
    state_dir: Path, cls: str, row: dict[str, Any], now: str, decision: bool = False
) -> None:
    create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(
            state_dir=state_dir,
            row=ModelExceptionRow(
                cls=cls,
                key=row["key"],
                source=row.get("source", "recorded"),
                evidence=row.get("evidence", ""),
                tried=row.get("tried", "recorded"),
                proposed_fix=row.get("proposed_fix", "recorded"),
                decision=decision,
            ),
            now=now,
        )
    )


def _lines(state_dir: Path, audience: str) -> tuple[list[dict[str, Any]], list[str]]:
    out = create_handler_exception_queue().handle(
        ModelExceptionQueueRequest(state_dir, audience)
    )
    return out.rows, out.lines


def test_host_swapping_detector_actor_holds_slots_until_two_clean_reads(
    tmp_path: Path,
) -> None:
    for row in SWAP["rows"]:
        assert swap_reasons(_reading(row))
    assert _tick(tmp_path, _reading(SWAP["rows"][0]), 0).silenced == {SWAP["host"]}
    clean = _reading(swap_in_kb_s=0.0, swap_used_frac=0.02, mem_psi_avg60=0.0)
    assert _tick(tmp_path, clean, 5).silenced == {SWAP["host"]}
    assert _tick(tmp_path, clean, 10).silenced == frozenset()
    # control: a host that keeps paging between clean reads stays held
    assert _tick(tmp_path, _reading(SWAP["rows"][1]), 15).silenced == {SWAP["host"]}
    assert _tick(tmp_path, clean, 20).silenced == {SWAP["host"]}


def test_bus_binding_degraded_detector_actor_retries_and_leaves_only_the_persisting_refusal(
    tmp_path: Path,
) -> None:
    for shape in BUS.values():
        assert bus_classify(shape) == "bus-binding-degraded"
    assert settle_case(
        tmp_path, BUS["health-read-timeout"], _ports(0), now=NOW
    ).resolved
    control = settle_case(tmp_path, BUS["no-lane-identity"], _ports(99), now=NOW)
    assert control.resolved is False


def test_host_unreadable_detector_actor_never_frees_memory_and_queues_a_down_host() -> (
    None
):
    rows = tuple(ModelHostUnreadableRow(**r) for r in UNREADABLE["recorded"])
    control = ModelHostUnreadableRow(**UNREADABLE["control"])
    assert all(unreadable_detect(r).cause.value != "unclassified" for r in rows)
    out = HandlerHostUnreadable().handle(
        ModelHostUnreadableRequest(
            rows=(*rows, control), max_retries=2, retries_done={}
        )
    )
    actions = [r.action for r in out.resolutions]
    assert actions[-1] is EnumUnreadableAction.QUEUE_FOR_OPERATOR
    assert all("free" not in r.proposal.lower() for r in out.resolutions[:-1])
    assert all(r.resolved_in_code for r in out.resolutions[:-1])


def test_cause_ticket_unresolved_detector_actor_resolves_under_the_standing_ticket(
    tmp_path: Path,
) -> None:
    assert all(cause_classify(r) is not None for r in CAUSE)

    def settle(standing: dict[str, str]) -> Any:
        return HandlerCauseTicketUnresolved().handle(
            ModelCauseTicketUnresolvedRequest(
                state_dir=tmp_path,
                rows=tuple(CAUSE),
                standing_tickets=standing,
                ticket_states={"OMN-22143": "Backlog"},
                now="2026-11-02T16:00:00Z",
            )
        )

    assert all(
        r.resolved for r in settle({"merge-sweep-diagnose": "OMN-22143"}).resolutions
    )
    assert not any(
        r.resolved for r in settle({}).resolutions
    )  # control: no standing ticket


def test_the_mechanize_record_names_the_lane_for_each_of_the_four_classes() -> None:
    assert set(MECHANIZED_CLASSES) == set(CLASSES)
    assert set(MECHANIZED_CLASSES.values()) == {"q-excmech-0435c"}


def test_exception_queue_mechanize_replay(tmp_path: Path) -> None:
    """Two recorded rows per class, then one control row per class a person rules on."""
    state = tmp_path / "q"
    state.mkdir()
    recorded = {
        "host-swapping": [
            {"key": f"host-swapping:{SWAP['host']}", "evidence": json.dumps(r)}
            for r in SWAP["rows"][:2]
        ],
        "bus-binding-degraded": [BUS["health-read-timeout"], BUS["no-lane-identity"]],
        "host-unreadable": [
            {"key": r["key"], "evidence": r["evidence"]}
            for r in UNREADABLE["recorded"][:2]
        ],
        "cause-ticket-unresolved": CAUSE[:2],
    }
    for cls, rows in recorded.items():
        for i, row in enumerate(rows):
            _emit(state, cls, row, f"2026-12-14T0{i}:00:00Z")
    for cls in CLASSES:
        _emit(
            state,
            cls,
            {**CONTROLS[cls], "key": CONTROLS[cls]["key"] + " control"},
            "2026-12-14T03:00:00Z",
            decision=True,
        )

    _, lines = _lines(state, "orchestrator")
    missing = [
        ln
        for ln in lines
        if ln.startswith("MISSING mechanize:")
        and ln.split(" | ")[0].split(":", 1)[1] in CLASSES
    ]
    assert missing == []
    operator_rows, _ = _lines(state, "operator")
    assert sorted(r["cls"] for r in operator_rows) == sorted(CLASSES)
