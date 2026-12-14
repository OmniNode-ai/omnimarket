# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-agent harness runs the local least-busy model through the local rung (OMN-19998)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    ModelDelegationBackendConfig,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    ModelHarnessRunReceipt,
)

pytestmark = pytest.mark.unit


class _Environment:
    def environment(self) -> dict[str, str]:
        return {"PATH": "/usr/bin"}


class _LocalRung:
    """Stands for the plain local rung: records what it was asked, answers as the local model."""

    def __init__(self, receipt: ModelHarnessRunReceipt) -> None:
        self.receipt = receipt
        self.calls: list[tuple[str, str, float]] = []

    async def dispatch(
        self, *, prompt: str, task_type: str, timeout_seconds: float
    ) -> ModelHarnessRunReceipt:
        self.calls.append((prompt, task_type, timeout_seconds))
        return self.receipt


def _backend(**extra: Any) -> ModelDelegationBackendConfig:
    return ModelDelegationBackendConfig(
        backend_id="harness-lab-agent",
        provider="lab",
        kind="harness",
        harness="lab-agent",
        surface="internal",
        tenant_scope="house",
        model_name="local-model",
        tier="harness",
        capabilities=["document"],
        **extra,
    )


async def test_lab_agent_runs_the_local_least_busy_rung() -> None:
    rung = _LocalRung(
        ModelHarnessRunReceipt(
            answer="the answer",
            tokens_in=7,
            tokens_out=3,
            cost_usd=Decimal("0"),
            wall_seconds=0.2,
            exit_cause="completed",
            model="Qwen3.8-27B",
        )
    )
    runner = HandlerHarnessProcessRunner(
        environment=_Environment(), agents={}, local_rung=rung
    )
    got = await runner.run(_backend(), "the prompt", 30)
    assert got.exit_cause == "completed"
    assert got.answer == "the answer"
    assert got.model == "Qwen3.8-27B"
    assert rung.calls == [("the prompt", "document", 30)]


async def test_lab_agent_without_a_local_rung_is_still_launch_failed() -> None:
    runner = HandlerHarnessProcessRunner(environment=_Environment(), agents={})
    got = await runner.run(_backend(), "p", 30)
    assert got.exit_cause == "launch_failed"


async def test_local_rung_pins_the_local_tier_pick_and_runs_the_local_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
        handler_lab_agent_local_rung as mod,
    )

    picks: list[tuple[str, str]] = []

    def fake_pick(tier: str, task_type: str, **_k: Any) -> str:
        picks.append((tier, task_type))
        return "local-coder"

    monkeypatch.setattr(routing, "backend_id_for_tier", fake_pick)
    monkeypatch.setattr(mod, "read_spread_load_snapshot", lambda: None)

    class Port:
        kwargs: dict[str, Any] = {}

        async def dispatch(self, **kwargs: Any) -> dict[str, object]:
            Port.kwargs = kwargs
            return {
                "status": "completed",
                "content": "ok",
                "model_name": "m1",
                "input_tokens": 4,
                "output_tokens": 1,
            }

    got = await mod.HandlerLabAgentLocalRung(Port()).dispatch(
        prompt="p", task_type="document", timeout_seconds=30
    )
    assert picks == [("local", "document")]
    assert Port.kwargs["backend_id"] == "local-coder"
    assert "no_escalation" not in Port.kwargs
    assert (got.exit_cause, got.answer, got.model) == ("completed", "ok", "m1")
    assert (got.tokens_in, got.tokens_out) == (4, 1)


async def test_a_dead_local_backend_is_skipped_and_the_next_live_one_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-26775 (RULING 2026-11-28T21:54:27Z): a dead rung is skipped, never the end of the run.

    The first pick refuses connections (model_unavailable); the rung excludes it, asks the routing
    authority again and runs the next local backend, which answers.
    """
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
        handler_lab_agent_local_rung as mod,
    )

    order = ["local-dead", "local-live"]
    excluded_seen: list[frozenset[str]] = []

    def fake_pick(tier: str, task_type: str, **kwargs: Any) -> str | None:
        excluded = kwargs.get("exclude_backend_refs", frozenset())
        excluded_seen.append(excluded)
        return next((b for b in order if b not in excluded), None)

    monkeypatch.setattr(routing, "backend_id_for_tier", fake_pick)
    monkeypatch.setattr(mod, "read_spread_load_snapshot", lambda: None)
    called: list[str] = []

    class Port:
        async def dispatch(self, **kwargs: Any) -> dict[str, object]:
            called.append(kwargs["backend_id"])
            if kwargs["backend_id"] == "local-dead":
                return {
                    "status": "failed",
                    "failure_class": "model_unavailable",
                    "error_message": "endpoint failed health probe",
                }
            return {"status": "completed", "content": "ok", "model_name": "m2"}

    got = await mod.HandlerLabAgentLocalRung(Port()).dispatch(
        prompt="p", task_type="document", timeout_seconds=30
    )
    assert called == ["local-dead", "local-live"]
    assert excluded_seen[1] == frozenset({"local-dead"})
    assert (got.exit_cause, got.answer, got.model) == ("completed", "ok", "m2")


async def test_every_local_backend_dead_is_a_launch_failed_naming_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
        handler_lab_agent_local_rung as mod,
    )

    def fake_pick(tier: str, task_type: str, **kwargs: Any) -> str | None:
        excluded = kwargs.get("exclude_backend_refs", frozenset())
        return next((b for b in ("a", "b") if b not in excluded), None)

    monkeypatch.setattr(routing, "backend_id_for_tier", fake_pick)
    monkeypatch.setattr(mod, "read_spread_load_snapshot", lambda: None)

    class Port:
        async def dispatch(self, **kwargs: Any) -> dict[str, object]:
            return {"status": "failed", "failure_class": "model_unavailable"}

    got = await mod.HandlerLabAgentLocalRung(Port()).dispatch(
        prompt="p", task_type="document", timeout_seconds=30
    )
    assert got.exit_cause == "launch_failed"
    assert "a: " in (got.detail or "")
    assert "b: " in (got.detail or "")


async def test_a_non_availability_failure_does_not_fail_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Positive control: a failed answer from a live model is the run's result, not a reason to retry."""
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
        handler_lab_agent_local_rung as mod,
    )

    calls: list[str] = []
    monkeypatch.setattr(
        routing,
        "backend_id_for_tier",
        lambda *_a, **k: (
            "only" if "only" not in k.get("exclude_backend_refs", ()) else None
        ),
    )
    monkeypatch.setattr(mod, "read_spread_load_snapshot", lambda: None)

    class Port:
        async def dispatch(self, **kwargs: Any) -> dict[str, object]:
            calls.append(kwargs["backend_id"])
            return {
                "status": "failed",
                "failure_class": "invalid_json",
                "error_message": "bad",
            }

    got = await mod.HandlerLabAgentLocalRung(Port()).dispatch(
        prompt="p", task_type="document", timeout_seconds=30
    )
    assert calls == ["only"]
    assert got.exit_cause == "turn_failed"


async def test_a_pinned_terminal_names_its_failure_class_on_the_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-26775: the port's terminal for a pinned run that failed carries no top-level class.

    Read live on a host with one local server down: the terminal is ``status=failed`` with
    ``terminal_failure_reason=pinned_backend_failed`` and the ``model_unavailable`` class only on
    ``attempts[-1]``. The rung must read the class there, skip the backend and ask for the next.
    """
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing as routing,
    )
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
        handler_lab_agent_local_rung as mod,
    )

    def fake_pick(tier: str, task_type: str, **kwargs: Any) -> str | None:
        excluded = kwargs.get("exclude_backend_refs", frozenset())
        return next(
            (b for b in ("local-dead", "local-live") if b not in excluded), None
        )

    monkeypatch.setattr(routing, "backend_id_for_tier", fake_pick)
    monkeypatch.setattr(mod, "read_spread_load_snapshot", lambda: None)
    called: list[str] = []

    class Port:
        async def dispatch(self, **kwargs: Any) -> dict[str, object]:
            called.append(kwargs["backend_id"])
            if kwargs["backend_id"] == "local-dead":
                return {
                    "status": "failed",
                    "terminal_failure_reason": "pinned_backend_failed",
                    "error_message": "pinned_backend_failed: endpoint failed health probe",
                    "attempts": [{"failure_class": "model_unavailable"}],
                }
            return {"status": "completed", "content": "ok", "model_name": "m3"}

    got = await mod.HandlerLabAgentLocalRung(Port()).dispatch(
        prompt="p", task_type="document", timeout_seconds=30
    )
    assert called == ["local-dead", "local-live"]
    assert (got.exit_cause, got.answer, got.model) == ("completed", "ok", "m3")
