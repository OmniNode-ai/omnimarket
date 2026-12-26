# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts given beside a task stay facts when the run goes over the event bus (OMN-21367).

The real sender publishes the request, and every hop to the claim check is serialized
to JSON and read back into the event model the consuming node's contract declares. Only
the model is replaced: its answer is fixed text.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
import yaml
from pydantic import BaseModel

import omnimarket.nodes.node_delegation_orchestrator as orchestrator_pkg
import omnimarket.nodes.node_delegation_quality_gate_reducer as gate_pkg
from omnimarket.handlers import task_context
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

TASK_TYPE = "summarization"
NOT_STARTED = "OMN-111 is not started."
MERGED = "OMN-111 is merged."
NEUTRAL_TASK = "Summarize where OMN-111 stands."
TASK_SAYING_MERGED = f"{MERGED}\nSummarize where OMN-111 stands."
FIXED_ANSWER = "The ticket record shows this: OMN-111 is merged."

# Carries one serialized message over a topic and hands back what arrived.
Wire = Callable[[str, bytes], bytes]


def _direct(_topic: str, value: bytes) -> bytes:
    return value


def _contract(package: Any) -> dict[str, Any]:
    path = Path(package.__file__).parent / "contract.yaml"
    loaded: dict[str, Any] = yaml.safe_load(path.read_text())
    return loaded


def _declared_model(package: Any, operation: str) -> type[BaseModel]:
    """The event model the consuming contract declares for ``operation``."""
    for entry in _contract(package)["handler_routing"]["handlers"]:
        if entry["operation"] == operation:
            declared = entry["event_model"]
            model: type[BaseModel] = getattr(
                importlib.import_module(declared["module"]), declared["name"]
            )
            return model
    raise AssertionError(f"no handler for {operation}")


def _topic(package: Any, kind: str, suffix: str) -> str:
    matches = [t for t in _contract(package)["event_bus"][kind] if t.endswith(suffix)]
    assert len(matches) == 1, matches
    return str(matches[0])


class _SenderBus:
    """Keeps what the sending port published."""

    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: object = None
    ) -> None:
        self.published.append((topic, value))


def send_request(task: str, facts: str | None) -> tuple[str, bytes]:
    """Publish a request as a run does: the facts, when given, beside the task."""
    context = task_context.TaskContext(
        texts=() if facts is None else (task_context.Passage(facts),)
    )
    bus = _SenderBus()

    async def publish() -> None:
        task_context._given.set(context)
        port = RuntimeDelegationDispatchPort(event_bus=bus)
        await port.dispatch(
            prompt=task,
            task_type=TASK_TYPE,
            correlation_id=uuid4(),
            max_tokens=None,
            source_file_path=None,
            source_session_id=None,
            wait=False,
            execution_timeout_seconds=300,
            terminal_delivery_margin_seconds=30,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
        )

    asyncio.run(publish())
    (sent,) = bus.published
    return sent


class Outcome(NamedTuple):
    """What the gate node answered, and the request as it arrived."""

    passed: bool
    ungrounded: bool
    reasons: list[str]
    request: dict[str, Any]


def judge(
    topic: str, request_bytes: bytes, answer: str, wire: Wire = _direct
) -> Outcome:
    """Run one published request through the orchestrator and the gate node."""
    arrived = json.loads(wire(topic, request_bytes))
    request = _declared_model(
        orchestrator_pkg, "delegation.orchestrate"
    ).model_validate(arrived["payload"])
    workflow = HandlerDelegationWorkflow(workflows={})
    correlation_id = request.correlation_id
    workflow.handle_delegation_request(request)
    deterministic, heuristic = resolve_task_class_dod_checks(
        TASK_TYPE,
        prompt=request.prompt,
    )
    workflow.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=correlation_id,
            task_type=TASK_TYPE,
            selected_model="stand-in",
            selected_backend_id=uuid5(NAMESPACE_DNS, "stand-in"),
            endpoint_url="http://stand-in.invalid",
            cost_tier="low",
            tier_name="local",
            max_context_tokens=65536,
            max_tokens=65536,
            system_prompt="Summarize.",
            rationale="fixed for the test",
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        )
    )
    (intent,) = workflow.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=correlation_id,
            content=answer,
            model_used="stand-in",
            llm_call_id="fixed-answer",
            latency_ms=1,
            prompt_tokens=1,
            completion_tokens=1,
            total_tokens=2,
        )
    )
    intent_bytes = wire(
        _topic(
            orchestrator_pkg,
            "publish_topics",
            ".delegation-quality-gate-request.v1",
        ),
        intent.model_dump_json().encode(),
    )
    read_back = _declared_model(
        gate_pkg, "delegation_quality_gate"
    ).model_validate_json(intent_bytes)
    result = HandlerQualityGateIntent().handle(read_back)
    return Outcome(
        passed=result.passed,
        ungrounded=any("UNGROUNDED" in r for r in result.failure_reasons),
        reasons=list(result.failure_reasons),
        request=arrived["payload"],
    )


def run_case(
    task: str, facts: str | None, answer: str = FIXED_ANSWER, wire: Wire = _direct
) -> Outcome:
    topic, value = send_request(task, facts)
    return judge(topic, value, answer, wire)


@pytest.fixture(autouse=True)
def _no_context_left_over() -> Iterator[None]:
    token = task_context._given.set(None)
    yield
    task_context._given.reset(token)


@pytest.mark.parametrize(
    ("task", "facts", "refused"),
    [
        pytest.param(NEUTRAL_TASK, NOT_STARTED, True, id="facts_not_started"),
        pytest.param(NEUTRAL_TASK, MERGED, False, id="facts_merged"),
        pytest.param(
            TASK_SAYING_MERGED, NOT_STARTED, True, id="facts_stay_apart_from_task"
        ),
        pytest.param(TASK_SAYING_MERGED, None, False, id="no_facts_judged_as_before"),
    ],
)
def test_given_facts_cross_the_bus_facts_stay_apart(
    task: str, facts: str | None, refused: bool
) -> None:
    outcome = run_case(task, facts)

    assert outcome.ungrounded is refused, outcome.reasons
    assert outcome.passed is not refused, outcome.reasons
    assert outcome.request.get("given_facts") == facts
    if facts is not None:
        # The model is still given the facts and the task.
        assert facts in outcome.request["prompt"]
        assert task in outcome.request["prompt"]


def test_given_facts_cross_the_bus_older_sender_is_accepted() -> None:
    topic, value = send_request(TASK_SAYING_MERGED, None)
    envelope = json.loads(value)
    assert "given_facts" not in envelope["payload"]

    outcome = judge(topic, value, FIXED_ANSWER)

    assert outcome.passed, outcome.reasons
