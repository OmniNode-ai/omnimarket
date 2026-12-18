# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick state of the landing pass lives in the store, not in files on one host (OMN-27691).

The rows are built from the landing controller script's own writes: the sidecar keys it writes at the end of its
decision (about 30), the strict-slot record, one decisions.jsonl row per kind and outcome the recorded ticks 16464 to
16763 performed (tests/fixtures/landing_act_inventory/recorded_ticks.json), and the ticks.jsonl receipt row. The
controller's log was not readable on the host that built this test, so each row is built from the controller code at
the cited line, one per kind and outcome the recorded ticks list.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.models.landing_tick_state import (
    EnumTickStateLog,
    EnumTickStateStatus,
    ModelLandingTickStateRequest,
    ModelTickStateTopics,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_tick_state import (
    HandlerPrLandingTickState,
    tick_state_topics,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
    ProtocolTopicLog,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
CONTRACT = (
    REPO / "src/omnimarket/nodes/node_pr_landing_bus_tick_effect" / "contract.yaml"
)
RECORDED = json.loads(
    (
        REPO / "tests" / "fixtures" / "landing_act_inventory" / "recorded_ticks.json"
    ).read_text(encoding="utf-8")
)
SCOPE = "OmniNode-ai/omnimarket"
TS = "2026-12-15T19:01:17Z"
# landing_controller.py:3940-3960, the keys the tick writes to the sidecar (controller line 3940 on)
SIDECAR_KEYS = [
    "external",
    "fix_settle",
    "lease_window",
    "external_seen",
    "companion_wait",
    "park_refusals",
    "gate_since",
    "cause_history",
    "snapshot_unreadable_hosts",
    "escalations",
    "external_judged",
    "head_dispatches",
    "no_result_inputs",
    "stale_refresh",
    "retarget",
    "judge_touches",
    "judge_formerly_held",
    "park_queue_retry",
    "queue_transient",
    "green_requeue",
    "head_escalation",
    "armed_since",
    "hostile_verdict",
    "hostile_review",
    "node_handover_clock",
    "green_held_clock",
    "facts_served",
]


def _sidecar() -> dict[str, object]:
    return {key: {"memo": key, "tick": 16763} for key in SIDECAR_KEYS}


def _decision_rows() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for key in sorted(RECORDED["performed"]):
        kind, outcome = key.split(":", 1)
        rows.append(
            {
                "ts": TS,
                "mode": "act",
                "tick": 16763,
                "kind": kind,
                "subject": "OmniNode-ai/omnimarket#7917",
                "outcome": outcome,
            }
        )
    return rows


def _receipt() -> dict[str, object]:
    return {
        "ts": TS,
        "mode": "act",
        "status": "OK",
        "tick": 16763,
        "performed": dict(RECORDED["performed"]),
    }


def _request(**over: object) -> ModelLandingTickStateRequest:
    base: dict[str, object] = {
        "correlation_id": uuid4(),
        "scope": SCOPE,
        "tick": 16763,
        "ts": TS,
        "mode": "act",
        "sidecar": _sidecar(),
        "sidecar_write": "replace",
        "strict_slot": {"slot": "OmniNode-ai/omnimarket#7917", "ts": TS},
        "decisions": _decision_rows(),
        "outcomes": [{"ts": TS, "tick": 16763, "kind": "merge", "outcome": "merged"}],
        "receipt": _receipt(),
    }
    base.update(over)
    return ModelLandingTickStateRequest.model_validate(base)


def _handler(log: InMemoryTopicLog | None = None) -> HandlerPrLandingTickState:
    services: dict[Any, Any] = {
        ProtocolTopicLog: log
        or InMemoryTopicLog(clock=lambda: datetime(2026, 12, 15, tzinfo=UTC)),
        ModelTickStateTopics: tick_state_topics(CONTRACT),
    }
    container: Any = SimpleNamespace(get_service=services.__getitem__)
    return HandlerPrLandingTickState(container)


def test_tick_state_records_every_kind_and_outcome_of_the_recorded_ticks() -> None:
    handler = _handler()
    result = handler.handle(_request())
    assert result.status is EnumTickStateStatus.RECORDED
    rows = handler.read_log(SCOPE, EnumTickStateLog.DECISIONS)
    assert [(r["kind"], r["outcome"]) for r in rows] == [
        (r["kind"], r["outcome"]) for r in _decision_rows()
    ]
    assert len(rows) == len(RECORDED["performed"])
    assert handler.read_log(SCOPE, EnumTickStateLog.OUTCOMES) == [
        {"ts": TS, "tick": 16763, "kind": "merge", "outcome": "merged"}
    ]


def test_tick_state_sidecar_memories_are_what_the_next_tick_reads() -> None:
    handler = _handler()
    handler.handle(_request())
    assert handler.read_sidecar(SCOPE) == _sidecar()


def test_tick_state_sidecar_merge_keeps_keys_the_update_does_not_name() -> None:
    handler = _handler()
    handler.handle(_request())
    handler.handle(
        _request(
            tick=16764,
            sidecar={"retarget": {"memo": "new"}, "extra": 1},
            sidecar_write="merge",
            decisions=[],
            outcomes=[],
            receipt=None,
        )
    )
    side = handler.read_sidecar(SCOPE)
    assert side["retarget"] == {"memo": "new"}
    assert side["extra"] == 1
    assert side["armed_since"] == {"memo": "armed_since", "tick": 16763}
    assert len(side) == len(SIDECAR_KEYS) + 1


def test_tick_state_replace_drops_keys_the_new_sidecar_does_not_carry() -> None:
    handler = _handler()
    handler.handle(_request())
    handler.handle(
        _request(sidecar={"external": {}}, decisions=[], outcomes=[], receipt=None)
    )
    assert handler.read_sidecar(SCOPE) == {"external": {}}


def test_tick_state_receipt_and_heartbeat_follow_the_newest_tick() -> None:
    handler = _handler()
    handler.handle(_request())
    later = "2026-12-15T19:06:17Z"
    handler.handle(
        _request(
            tick=16764,
            ts=later,
            receipt={"ts": later, "mode": "act", "status": "DEGRADED", "tick": 16764},
        )
    )
    receipts = handler.read_log(SCOPE, EnumTickStateLog.RECEIPTS)
    assert [r["tick"] for r in receipts] == [16763, 16764]
    assert receipts[0]["performed"] == RECORDED["performed"]
    assert handler.heartbeat(SCOPE) == later


def test_tick_state_strict_slot_is_the_newest_record() -> None:
    handler = _handler()
    handler.handle(_request())
    handler.handle(_request(strict_slot={"slot": "OmniNode-ai/omnimarket#7918"}))
    assert handler.read_strict_slot(SCOPE) == {"slot": "OmniNode-ai/omnimarket#7918"}


def test_tick_state_is_shared_between_hosts_through_the_log_alone() -> None:
    log = InMemoryTopicLog()
    _handler(log).handle(_request())
    other = _handler(log)
    assert other.read_sidecar(SCOPE) == _sidecar()
    assert other.heartbeat(SCOPE) == TS
    assert other.read_sidecar("OmniNode-ai/other") == {}


def test_tick_state_replayed_request_records_once() -> None:
    handler = _handler()
    request = _request()
    handler.handle(request)
    again = handler.handle(request)
    assert again.status is EnumTickStateStatus.ALREADY_RECORDED
    assert len(handler.read_log(SCOPE, EnumTickStateLog.DECISIONS)) == len(
        RECORDED["performed"]
    )


def test_tick_state_topics_are_the_contract_declared_outputs() -> None:
    topics = tick_state_topics(CONTRACT).model_dump()
    assert topics["sidecar_topic"] == (
        "onex.evt.omnimarket.pr-landing-tick-sidecar-recorded.v1"
    )
    assert topics["strict_slot_topic"] == (
        "onex.evt.omnimarket.pr-landing-tick-strict-slot-recorded.v1"
    )
    assert topics["log_topic"] == "onex.evt.omnimarket.pr-landing-tick-log-recorded.v1"
    assert topics["receipt_topic"] == (
        "onex.evt.omnimarket.pr-landing-tick-receipt-recorded.v1"
    )
    assert topics["marker_topic"] == (
        "onex.evt.omnimarket.pr-landing-tick-state-marker-recorded.v1"
    )
