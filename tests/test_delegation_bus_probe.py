# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation bus probe: tick -> delegation request -> terminal -> board probe result -> projection fold.

Exemplar: tests/test_golden_chain_hook_chain_probe_trigger_effect.py and tests/test_hook_chain_probe_wiring.py.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.delegation_bus_probe import (
    decode_probe_issued_at,
    encode_probe_correlation_id,
)
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.handlers.handler_delegation_bus_probe_judge import (
    HandlerDelegationBusProbeJudge,
)
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.models import (
    ModelDelegationBusProbeTerminal,
)
from omnimarket.nodes.node_delegation_bus_probe_trigger_effect.handlers.handler_delegation_bus_probe_trigger import (
    HandlerDelegationBusProbeTrigger,
)
from omnimarket.nodes.node_projection_board_probe_results.handlers.board_probe_results_fold import (
    HandlerProjectionBoardProbeResults,
)
from omnimarket.nodes.node_projection_board_probe_results.models import (
    EnumBoardProbeOutcome,
    ModelBoardProbeResultPayload,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[1] / "src/omnimarket/nodes"
_T0 = datetime(2026, 12, 9, 22, 30, 0, tzinfo=UTC)
_COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
_FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"


def _contract(node: str) -> dict:
    return yaml.safe_load((_NODES / node / "contract.yaml").read_text("utf-8"))


def _tick(now: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


def _terminal(
    topic: str, correlation_id: UUID, **payload: object
) -> ModelDelegationBusProbeTerminal:
    body = {"correlation_id": str(correlation_id), **payload}
    return ModelDelegationBusProbeTerminal.model_validate(
        {**body, "_topic": topic, "_observed_at": _T0 + timedelta(seconds=20)}
    )


def _good(correlation_id: UUID) -> ModelDelegationBusProbeTerminal:
    return _terminal(
        _COMPLETED,
        correlation_id,
        content="pong",
        quality_passed=True,
        latency_ms=4200,
        model_used="m",
    )


def test_trigger_publishes_one_request_per_interval() -> None:
    handler = HandlerDelegationBusProbeTrigger(interval_seconds=900)
    first = handler.handle(_tick(_T0))
    assert first is not None
    assert first.prompt == "Reply with exactly the word: pong"
    assert decode_probe_issued_at(first.correlation_id) == _T0
    assert handler.handle(_tick(_T0 + timedelta(seconds=60))) is None
    assert handler.handle(_tick(_T0 + timedelta(seconds=900))) is not None


def test_probe_id_codec_ignores_any_other_id() -> None:
    assert decode_probe_issued_at(uuid4()) is None


def test_green_terminal_reads_pass_and_the_projection_keeps_it() -> None:
    request = HandlerDelegationBusProbeTrigger().handle(_tick(_T0))
    assert request is not None
    result = HandlerDelegationBusProbeJudge(build_sha="abc").handle(
        _good(request.correlation_id)
    )
    assert result is not None
    assert result.outcome == "PASS"
    assert result.reasons == ["ok"]
    # The wire payload is accepted verbatim by the projection that the beta board reads.
    payload = ModelBoardProbeResultPayload.model_validate(
        result.model_dump(mode="json")
    )
    row = HandlerProjectionBoardProbeResults().handle(payload).row
    assert row.outcome is EnumBoardProbeOutcome.PASS
    assert row.check_id == "delegation-bus-probe"
    assert row.execution_id == str(request.correlation_id)


@pytest.mark.parametrize(
    ("topic", "payload", "reason"),
    [
        (_FAILED, {"content": "", "failure_reason": "x"}, "terminal-failed"),
        (
            _COMPLETED,
            {"content": "pong", "quality_passed": False, "latency_ms": 1},
            "quality-not-passed",
        ),
        (
            _COMPLETED,
            {"content": "", "quality_passed": True, "latency_ms": 1},
            "result-dropped",
        ),
        (
            _COMPLETED,
            {"content": "ping", "quality_passed": True, "latency_ms": 1},
            "wrong-answer",
        ),
        (
            _COMPLETED,
            {"content": "pong", "quality_passed": True, "latency_ms": 700_000},
            "over-bound",
        ),
    ],
)
def test_known_bad_terminal_reads_fail_with_its_reason(
    topic: str, payload: dict, reason: str
) -> None:
    cid = encode_probe_correlation_id(_T0)
    result = HandlerDelegationBusProbeJudge().handle(_terminal(topic, cid, **payload))
    assert result is not None
    assert result.outcome == "FAIL"
    assert reason in result.reasons
    assert result.sha == "unknown"


def test_a_terminal_that_is_not_a_probe_is_ignored() -> None:
    assert (
        HandlerDelegationBusProbeJudge().handle(
            _terminal(_COMPLETED, uuid4(), content="pong", quality_passed=True)
        )
        is None
    )


def test_wiring_request_topic_is_served_and_result_topic_is_folded() -> None:
    trigger = _contract("node_delegation_bus_probe_trigger_effect")
    judge = _contract("node_delegation_bus_probe_judge_effect")
    orchestrator = _contract("node_delegation_orchestrator")
    projection = _contract("node_projection_board_probe_results")
    # The trigger's request has a server (the delegation orchestrator) and the judge reads its answers.
    assert trigger["terminal_event"] in orchestrator["event_bus"]["subscribe_topics"]
    assert set(judge["event_bus"]["subscribe_topics"]) <= set(
        orchestrator["event_bus"]["publish_topics"]
    )
    # The judge's result has a consumer: the projection the beta board reads.
    assert judge["terminal_event"] in projection["event_bus"]["subscribe_topics"]
    assert trigger["probe_schedule"]["probe_interval_seconds"] == 900


def test_wiring_topics_are_the_declared_literals() -> None:
    trigger = _contract("node_delegation_bus_probe_trigger_effect")
    judge = _contract("node_delegation_bus_probe_judge_effect")
    assert trigger["terminal_event"] == "onex.cmd.omnibase-infra.delegation-request.v1"
    assert trigger["event_bus"]["publish_topics"] == [
        "onex.cmd.omnibase-infra.delegation-request.v1"
    ]
    assert judge["terminal_event"] == "onex.evt.omnibase-infra.board-probe-result.v1"
    assert judge["event_bus"]["publish_topics"] == [
        "onex.evt.omnibase-infra.board-probe-result.v1"
    ]
