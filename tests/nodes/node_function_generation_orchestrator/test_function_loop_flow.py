# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The orchestrator folds each message through the reducer and sends what it returns (OMN-28423)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.enums import EnumMessageCategory
from pydantic import BaseModel

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumGenerationLevel,
    EnumRunOutcome,
    ModelGenerationAnswered,
    ModelGenerationCallSent,
    ModelGenerationEnded,
    ModelGenerationRunAdmitted,
    ModelGenerationStateReduced,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
)
from omnimarket.nodes import node_function_generation_orchestrator as node_package
from omnimarket.nodes.node_function_generation_orchestrator.handlers import (
    handler_function_generation_orchestrator as overlay,
)
from omnimarket.nodes.node_function_generation_orchestrator.handlers.handler_function_generation_orchestrator import (
    HandlerFunctionGenerationOrchestrator,
)
from tests.nodes.node_function_generation_orchestrator.loop_bus import LoopBus
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    RIGHT,
    answer,
    run_request,
    run_tests,
)
from tests.nodes.node_function_generation_reducer.test_function_loop import Run

_CONTRACT = yaml.safe_load(
    (Path(node_package.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
)
_REDUCER = yaml.safe_load(
    (
        Path(node_package.__file__).parents[1]
        / "node_function_generation_reducer"
        / "contract.yaml"
    ).read_text(encoding="utf-8")
)


def _drive() -> list[Any]:
    """Answer every task with the recorded body and run every test, to the end."""
    bus = LoopBus()
    queue = bus.deliver(run_request())
    sent: list[Any] = []
    functions: dict[object, str] = {}
    while queue:
        message = queue.pop(0)
        sent.append(message)
        if isinstance(message, ModelGenerationTaskRequested):
            functions[message.task_correlation_id] = message.function
        elif isinstance(message, ModelTestRunRequest):
            queue.extend(bus.deliver(run_tests(message)))
        elif isinstance(message, ModelDelegationRequest):
            task = next(
                e
                for e in queue
                if isinstance(e, ModelGenerationTaskRequested)
                and e.task_correlation_id == message.correlation_id
            )
            reply = answer(message.correlation_id, RIGHT[task.function])
            queue.extend(
                bus.deliver(ModelGenerationAnswered.model_validate(reply.model_dump()))
            )
    return sent


def test_next_part_starts_after_the_one_before_it_ended() -> None:
    sent = _drive()
    tasks = [e for e in sent if isinstance(e, ModelGenerationTaskRequested)]
    assert [t.part for t in tasks] == ["pricing"] * 3 + ["printing"]
    verdicts = [e for e in sent if isinstance(e, ModelGenerationVerdict)]
    pricing_passed = next(v for v in verdicts if v.item == "pricing" and not v.failed)
    assert sent.index(pricing_passed) < sent.index(tasks[3])
    (end,) = [e for e in sent if isinstance(e, ModelGenerationEnded)]
    assert end.outcome is EnumRunOutcome.TESTS_PASSED
    assert [v.level.value for v in verdicts][-1] == "workflow"


def test_every_published_message_has_its_declared_topic() -> None:
    declared = {e["event_type"]: e["topic"] for e in _CONTRACT["published_events"]}
    produced = {type(m).__name__.removeprefix("Model"): m for m in _drive()}
    # The receipts and the run's admission go back to the reducer and leave no trace here.
    internal = {"GenerationRunAdmitted", "GenerationCallSent", "GenerationReplyArrived"}
    assert set(produced) == set(declared) - internal
    assert (
        declared["GenerationRunAdmitted"]
        == "onex.evt.omnimarket.function-generation-admitted.v1"
    )
    assert (
        declared["DelegationRequest"] == "onex.cmd.omnibase-infra.delegation-request.v1"
    )
    assert (
        declared["TestRunRequest"]
        == "onex.cmd.omnimarket.function-generation-test-run-requested.v1"
    )
    assert (
        declared["GenerationTaskRequested"]
        == "onex.evt.omnimarket.function-generation-task-requested.v1"
    )
    assert (
        declared["GenerationVerdict"]
        == "onex.evt.omnimarket.function-generation-verdict.v1"
    )
    assert (
        declared["GenerationEnded"]
        == "onex.evt.omnimarket.function-generation-ended.v1"
    )
    assert (
        declared["GenerationCallSent"]
        == "onex.evt.omnimarket.function-generation-call-sent.v1"
    )
    assert (
        declared["GenerationReplyArrived"]
        == "onex.evt.omnimarket.function-generation-reply-arrived.v1"
    )
    assert sorted(declared.values()) == sorted(_CONTRACT["event_bus"]["publish_topics"])


def test_next_part_starts_nothing_for_a_message_of_no_run() -> None:
    reply = answer(run_request().correlation_id, "return 1")
    bus = LoopBus()
    assert bus.deliver(ModelGenerationAnswered.model_validate(reply.model_dump())) == []
    assert bus.rows == {}


def test_an_unset_stored_limit_reads_as_none() -> None:
    assert overlay.load_limits(environ={}) is None


def test_each_route_declares_the_category_its_topic_names() -> None:
    """The runtime refuses to boot on a declared category that disagrees with the topic."""
    for entry in (
        *_CONTRACT["handler_routing"]["handlers"],
        *_REDUCER["handler_routing"]["handlers"],
    ):
        declared = entry.get("message_category")
        if declared is not None:
            derived = EnumMessageCategory.from_topic(entry["topic"])
            assert derived is not None
            assert declared == derived.value, entry["operation"]


def test_each_answer_route_accepts_what_delegation_publishes() -> None:
    """A published answer carries routing fields beside the text; a route that refuses them loses every answer."""
    published = {
        "correlation_id": "00000000-0000-4000-8000-000000000001",
        "task_type": "code_generation",
        "model_used": "recorded",
        "endpoint_url": "recorded",
        "content": "return 1",
        "quality_passed": True,
        "latency_ms": 1,
        "fallback_to_claude": False,
        "route": "recorded",
        "provider": "local",
        "operational_outcome": "completed",
        "content_verdict": "usable",
        "quality_score": 0.9,
    }
    replies = [
        entry
        for entry in _CONTRACT["handler_routing"]["handlers"]
        if entry["topic"].startswith("onex.evt.omnibase-infra.delegation-")
    ]
    assert len(replies) == 2
    for entry in replies:
        named = entry["event_model"]
        model = getattr(importlib.import_module(named["module"]), named["name"])
        failed = entry["topic"].endswith("delegation-failed.v1")
        changed = {
            "quality_passed": False,
            "failure_reason": "no model served it",
            "operational_outcome": None,
            "content_verdict": None,
        }
        model.model_validate({**published, **changed} if failed else published)


def test_the_reducer_publishes_its_events_on_their_declared_topics() -> None:
    declared = {e["event_type"]: e["topic"] for e in _REDUCER["published_events"]}
    assert (
        declared["GenerationStateReduced"]
        == "onex.evt.omnimarket.function-generation-state-reduced.v1"
    )
    assert (
        declared["GenerationCheckDue"]
        == "onex.evt.omnimarket.function-generation-check-due.v1"
    )
    assert (
        declared["GenerationPageDue"]
        == "onex.evt.omnimarket.function-generation-page-due.v1"
    )
    assert (
        declared["GenerationEarlierRunDue"]
        == "onex.evt.omnimarket.function-generation-earlier-run-due.v1"
    )
    assert sorted(declared.values()) == sorted(_REDUCER["event_bus"]["publish_topics"])


def _given(message: BaseModel) -> tuple[str, dict[str, object]]:
    return type(message).__name__.removeprefix("Model"), message.model_dump()


def test_next_part_starts_only_by_passing_what_it_was_given() -> None:
    orchestrator = HandlerFunctionGenerationOrchestrator(limits=lambda: None)
    request = run_request()
    for _ in range(2):
        admitted = orchestrator.handle(request)
        assert len(admitted) == 1
        assert isinstance(admitted[0], ModelGenerationRunAdmitted)
        assert admitted[0].request == request
        assert admitted[0].limits is None
    out = Run().feed(run_request())
    emissions = (
        *out.emissions,
        ModelGenerationVerdict(
            run_id=request.correlation_id,
            contract_hash="h",
            level=EnumGenerationLevel.FUNCTION,
            item="line_total",
            passed=(),
            failed=("line_two",),
            kept=False,
            tries=1,
        ),
    )
    for open_ in (True, False):
        state = ModelGenerationStateReduced(
            run_id=request.correlation_id, open=open_, emissions=emissions
        )
        for _ in range(2):
            sent = orchestrator.handle(state)
            receipts = [m for m in sent if isinstance(m, ModelGenerationCallSent)]
            # The node returns its own class for each: the same kind and the same values.
            assert sent[: len(receipts)] == receipts
            assert [_given(m) for m in sent[len(receipts) :]] == [
                _given(e) for e in emissions
            ]
            assert [r.call_id for r in receipts] == [
                e.correlation_id
                for e in emissions
                if isinstance(e, ModelDelegationRequest | ModelTestRunRequest)
            ]
