# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lost quality authority must leave a failed terminal for the metered call."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.inference.task_class_authority import (
    _loaded_reasoning_preamble_policy,
    load_task_class_authority,
    resolve_reasoning_preamble_policy,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_local_dispatch_escalation_omn13849 import (
    _TIER_BACKEND_ID,
    _install_ladder,
    _PerTierEffect,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_local_dispatch_run_steps_omn19987 import (
    _RecordingPublisher,
    _steps,
    _stored,
)

pytestmark = pytest.mark.unit
_ANSWER = "unvalidated-sentinel"
_LOCAL = _TIER_BACKEND_ID["local"]


class _Publisher(_RecordingPublisher, EmitEffectTopicPublisher):
    """Collect terminal and step events locally through the same interface."""


def test_preamble_policy_recovers_after_temporary_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loaded_reasoning_preamble_policy.cache_clear()
    policy = load_task_class_authority().reasoning_preamble
    assert policy is not None
    with monkeypatch.context() as patch:
        patch.setattr(
            load_task_class_authority, "_default_path", tmp_path / "missing.yaml"
        )
        assert resolve_reasoning_preamble_policy() is None
    assert resolve_reasoning_preamble_policy() == policy


def _check_evidence(
    db: Path, publisher: _RecordingPublisher, cid: UUID, trace: UUID
) -> str:
    steps = _steps(publisher, cid)
    stored = _stored(db, cid)
    expected = [
        (1, "request", "succeeded"),
        (2, "routing_decision", "succeeded"),
        (3, "provider_call", "succeeded"),
        (4, "quality_gate", "failed"),
        (5, "terminal", "failed"),
    ]
    for rows in (steps, stored):
        assert [
            (r["step_sequence"], r["step_kind"], r["outcome"]) for r in rows
        ] == expected
        assert rows[-1]["failing_step_sequence"] == 4
    (event,) = [
        e
        for e in publisher.published
        if e["event_type"] in {"delegate_skill.failed", "delegate_skill.completed"}
    ]
    assert event["event_type"] == "delegate_skill.failed"
    assert event["event_id"] == f"delegate-skill-terminal-{cid}"
    payload = event["payload"]
    assert payload["correlation_id"] == str(cid)
    assert payload["trace_id"] == str(trace)
    assert payload["status"] == "failed"
    assert payload["quality_gate_passed"] is False
    assert payload["actual_score"] is payload["required_bar"] is None
    assert len(payload["attempts"]) == 1
    assert payload["metrics"]["input_tokens"] == 11
    assert payload["metrics"]["output_tokens"] == 22

    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT correlation_id, prompt_tokens, completion_tokens, total_tokens, usage_source FROM llm_call_metrics"
        ).fetchall() == [(str(cid), 11, 22, 33, "measured")]
        assert conn.execute(
            "SELECT input_tokens, output_tokens FROM usage_by_model_day_calls"
        ).fetchall() == [(11, 22)]
        conn.row_factory = sqlite3.Row
        (row,) = conn.execute("SELECT * FROM delegation_events").fetchall()
    assert row["correlation_id"] == str(cid)
    assert row["trace_id"] == str(trace)
    assert row["terminal_ok"] == row["quality_gate_passed"] == 0
    assert row["actual_score"] is row["required_bar"] is None
    assert (row["tokens_input"], row["tokens_output"]) == (11, 22)
    assert len(json.loads(row["attempt_history"])) == 1
    return repr((publisher.published, dict(row), [dict(step) for step in stored]))


@pytest.mark.parametrize("backend_id", [_LOCAL, None], ids=["pinned", "unpinned"])
async def test_missing_authority_after_provider_keeps_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend_id: str | None
) -> None:
    _install_ladder(monkeypatch, max_escalations=2)
    effect = _PerTierEffect(pass_tiers=frozenset({"local"}))
    missing = tmp_path / "private-authority" / "task_class_contracts.v1.yaml"

    def disappear(
        request: ModelLlmDelegationCallRequest,
    ) -> ModelLlmDelegationCallResult:
        result = effect(request)
        # Keep the file unavailable through terminal construction. No actual
        # package file is moved, and all pre-dispatch lookups use the real file.
        monkeypatch.setattr(load_task_class_authority, "_default_path", missing)
        return result.model_copy(
            update={
                "content": json.dumps({"code": _ANSWER}),
                "usage_source": EnumUsageSource.MEASURED,
            }
        )

    db = tmp_path / "evidence.sqlite"
    publisher = _Publisher()
    port = LocalDelegationDispatchPort(
        effect_handler=disappear,
        effect_process_boundary=False,
        evidence_db_path=db,
        run_step_publisher=publisher,
        terminal_publisher=publisher,
    )
    trace = uuid4()
    request = ModelDelegateSkillRequest(
        prompt="Return one code.",
        task_type="summarization",
        source="codex",
        trace_id=trace,
        span_id=uuid4(),
        backend_id=backend_id,
        quality_contract_mode="replace_task_class",
        response_contract={
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
            "additionalProperties": False,
        },
    )
    terminal = await HandlerDelegateSkill(dispatch_port=port).handle(request)
    assert effect.calls == ["local"]
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert terminal.correlation_id == request.correlation_id
    assert terminal.trace_id == trace
    assert terminal.status == "failed"
    assert not terminal.quality_gate_passed
    assert terminal.quality_score is terminal.required_quality_bar is None
    assert terminal.response == ""
    assert terminal.escalation_count == 0
    assert terminal.attempts_count == len(terminal.attempts) == 1
    attempt = terminal.attempts[0]
    assert attempt.backend_id == _LOCAL
    assert attempt.quality_gate_passed is False
    assert attempt.quality_score is None
    metrics = terminal.metrics
    assert (metrics.input_tokens, metrics.output_tokens, metrics.total_tokens) == (
        11,
        22,
        33,
    )
    evidence = _check_evidence(db, publisher, request.correlation_id, trace)
    for surface in (terminal.model_dump_json(), evidence):
        assert _ANSWER not in surface
        assert str(tmp_path) not in surface


@pytest.mark.parametrize("timeout_first", [False, True], ids=["refusal", "timeout"])
async def test_missing_authority_on_second_rung_keeps_prior_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeout_first: bool
) -> None:
    _install_ladder(monkeypatch, max_escalations=2)
    effect = _PerTierEffect(pass_tiers=frozenset({"cheap_cloud"}))

    def disappear_after_second_call(
        request: ModelLlmDelegationCallRequest,
    ) -> ModelLlmDelegationCallResult:
        result = effect(request)
        if len(effect.calls) == 2:
            monkeypatch.setattr(
                load_task_class_authority, "_default_path", tmp_path / "missing.yaml"
            )
            return result.model_copy(update={"content": json.dumps({"code": _ANSWER})})
        if timeout_first:
            return result.model_copy(
                update={
                    "success": False,
                    "failure_class": EnumDelegationFailureClass.TIMEOUT,
                    "content": "",
                    "error_message": "timed out",
                }
            )
        return result

    db = tmp_path / "evidence.sqlite"
    publisher = _Publisher()
    port = LocalDelegationDispatchPort(
        effect_handler=disappear_after_second_call,
        effect_process_boundary=False,
        evidence_db_path=db,
        run_step_publisher=publisher,
        terminal_publisher=publisher,
    )
    request = ModelDelegateSkillRequest(
        prompt="explain the tradeoff",
        task_type="research",
        source="codex",
        response_contract={
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
            "additionalProperties": False,
        },
    )
    terminal = await HandlerDelegateSkill(dispatch_port=port).handle(request)
    assert effect.calls == ["local", "cheap_cloud"]
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert terminal.response == ""
    assert terminal.quality_score is None
    assert terminal.attempts_count == len(terminal.attempts) == 2
    assert terminal.attempts[-1].quality_score is None
    assert terminal.metrics.cost_usd == pytest.approx(0.011)
    steps = _steps(publisher, request.correlation_id)
    assert steps[-1]["failing_step_sequence"] == (6 if timeout_first else 7)
    assert terminal.terminal_failure_cause is not None
    assert steps[-1]["failure_cause"] == terminal.terminal_failure_cause.value
    with closing(sqlite3.connect(db)) as conn:
        # Metering books both calls' cost and only the deciding call's tokens.
        calls = conn.execute(
            "SELECT input_tokens, output_tokens, cost_usd FROM usage_by_model_day_calls ORDER BY call_id"
        ).fetchall()
    assert [(x, y) for x, y, _ in calls] == [(0, 0), (11, 22)]
    assert [float(cost) for _, _, cost in calls] == pytest.approx([0.001, 0.010])
    assert _ANSWER not in terminal.model_dump_json()
