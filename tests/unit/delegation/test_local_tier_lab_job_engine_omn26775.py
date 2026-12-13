# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-job runner places a lane on the local tier the way it places GLM and Codex (OMN-26775)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from omnimarket.models.delegation.model_delegation_target import (
    ModelDelegationTargetRequest,
)
from omnimarket.models.lab_job import ModelLabJobSpec
from omnimarket.models.model_harness_backend_call import ModelHarnessRunReceipt
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_delegation_target import (
    HandlerDelegationTarget,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_lab_job_delegation import (
    HandlerLabJobDelegation,
)

pytestmark = pytest.mark.unit


def _spec(engine: str) -> ModelLabJobSpec:
    return ModelLabJobSpec.model_validate(
        {
            "job_id": "lj-0123456789abcdef",
            "kind": "lane",
            "brief": "Summarize the README in one sentence.",
            "repo": "OmniNode-ai/omnimarket",
            "ref": "a" * 40,
            "engine": engine,
            "time_box_min": 5,
            "done_criteria": [{"kind": "exit_zero"}],
            "parent_lane": "test",
            "ticket": "OMN-26775",
        }
    )


class _Store:
    def __init__(self) -> None:
        self.transitions: list[Any] = []

    async def claim(self, spec: Any, runtime_id: str) -> bool:
        return True

    async def append(self, value: Any) -> None:
        self.transitions.append(value)

    async def finish(self, job_id: str, result: Any) -> None:
        pass

    async def flush(self, bus: Any) -> None:
        pass


class _Target:
    def __init__(self) -> None:
        self.requests: list[ModelDelegationTargetRequest] = []

    async def handle(self, value: ModelDelegationTargetRequest) -> Any:
        from omnimarket.models.delegation.model_delegation_target import (
            ModelDelegationTargetResult,
        )

        self.requests.append(value)
        return ModelDelegationTargetResult(
            request_id=value.request_id,
            target=value.target,
            status="completed",
            exit_code=0,
            content="report",
        )


async def test_runner_accepts_the_local_tier_and_places_it_on_the_lab_agent_target() -> (
    None
):
    store, target = _Store(), _Target()
    await HandlerLabJobDelegation(
        store=store, target_handler=target, event_bus=object(), runtime_id="lab"
    ).handle(_spec("local"))
    assert [r.target for r in target.requests] == ["lab-agent"]
    assert store.transitions[-1].row.state.value == "done"


def test_runner_refuses_an_unknown_engine() -> None:
    with pytest.raises(ValidationError):
        _spec("not-a-tier")


class _Rung:
    def __init__(self, receipt: ModelHarnessRunReceipt) -> None:
        self.receipt = receipt
        self.calls: list[tuple[str, str, float]] = []

    async def dispatch(
        self, *, prompt: str, task_type: str, timeout_seconds: float
    ) -> ModelHarnessRunReceipt:
        self.calls.append((prompt, task_type, timeout_seconds))
        return self.receipt


def _request() -> ModelDelegationTargetRequest:
    return ModelDelegationTargetRequest(
        request_id=uuid4(),
        target="lab-agent",
        brief="Say hello.",
        call_site="lab_job",
        repo="OmniNode-ai/omnimarket",
        commit_sha="a" * 40,
        timeout_seconds=300,
    )


class _Environment:
    def environment(self) -> dict[str, str]:
        return {"PATH": "/usr/bin"}


def _handler(rung: _Rung | None) -> HandlerDelegationTarget:
    config = {
        "call_sites": {"lab_job": {"targets": ["lab-agent"], "timeout_seconds": 600}}
    }
    return HandlerDelegationTarget(
        event_bus=object(),
        config=config,
        dependencies={
            "omnimarket.protocols.protocol_process_environment.ProtocolProcessEnvironment": _Environment()
        },
        local_rung=rung,
    )


async def test_lab_agent_target_finishes_with_the_local_rungs_answer() -> None:
    rung = _Rung(
        ModelHarnessRunReceipt(
            answer="hello", wall_seconds=0.1, exit_cause="completed", model="m"
        )
    )
    got = await _handler(rung).handle(_request())
    assert (got.status, got.exit_code, got.content, got.model_used) == (
        "completed",
        0,
        "hello",
        "m",
    )
    assert rung.calls == [("Say hello.", "document", 300)]


async def test_lab_agent_target_with_a_failing_rung_is_failed() -> None:
    failing = _Rung(
        ModelHarnessRunReceipt(
            wall_seconds=0.1, exit_cause="launch_failed", detail="nothing"
        )
    )
    got = await _handler(failing).handle(_request())
    assert got.status == "failed"
    assert got.exit_code == 1


def test_lane_dispatch_models_accept_the_local_engine_and_refuse_an_unknown_one() -> (
    None
):
    """The placement-side model enum (opus, sonnet, codex, glm, code-edit, shell) gains local."""
    from omnimarket.models.lane_dispatch.model_lane_dispatch import (
        ModelLaneDispatchModelRequirement,
    )

    got = ModelLaneDispatchModelRequirement.model_validate(
        {"model": "local", "fields": ["task"]}
    )
    assert got.model.value == "local"
    with pytest.raises(ValidationError):
        ModelLaneDispatchModelRequirement.model_validate(
            {"model": "not-a-tier", "fields": ["task"]}
        )
