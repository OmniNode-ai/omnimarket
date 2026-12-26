# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The orchestrator folds each message through the reducer and sends what it returns (OMN-28423)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumRunOutcome,
    ModelGenerationEnded,
    ModelGenerationTaskRequested,
    ModelGenerationVerdict,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_function_generation_orchestrator import overlay
from omnimarket.nodes.node_function_generation_orchestrator.handlers import (
    HandlerFunctionGenerationOrchestrator,
    handler_function_generation_orchestrator,
)
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    RIGHT,
    answer,
    run_request,
    run_tests,
)

_CONTRACT = yaml.safe_load(
    (Path(overlay.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
)


@pytest.fixture(autouse=True)
def _no_runs_from_another_test() -> None:
    handler_function_generation_orchestrator.RUNS.clear()


def _limits() -> ModelFunctionGenerationOverlay:
    return ModelFunctionGenerationOverlay(
        max_tries_without_progress=3, max_unserved_calls=2
    )


def _drive() -> list[Any]:
    """Answer every task with the recorded body and run every test, to the end."""
    node = HandlerFunctionGenerationOrchestrator(limits=_limits)
    queue = node.handle(run_request())
    sent: list[Any] = []
    functions: dict[object, str] = {}
    while queue:
        message = queue.pop(0)
        sent.append(message)
        if isinstance(message, ModelGenerationTaskRequested):
            functions[message.task_correlation_id] = message.function
        elif isinstance(message, ModelTestRunRequest):
            queue.extend(node.handle(run_tests(message)))
        elif isinstance(message, ModelDelegationRequest):
            task = next(
                e
                for e in queue
                if isinstance(e, ModelGenerationTaskRequested)
                and e.task_correlation_id == message.correlation_id
            )
            queue.extend(
                node.handle(answer(message.correlation_id, RIGHT[task.function]))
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
    assert end.outcome is EnumRunOutcome.WORKS
    assert [v.level.value for v in verdicts][-1] == "workflow"


def test_every_published_message_has_its_declared_topic() -> None:
    declared = {e["event_type"]: e["topic"] for e in _CONTRACT["published_events"]}
    produced = {type(m).__name__.removeprefix("Model"): m for m in _drive()}
    assert set(produced) == set(declared)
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
    assert sorted(declared.values()) == sorted(_CONTRACT["event_bus"]["publish_topics"])


def test_next_part_starts_nothing_for_a_message_of_no_run() -> None:
    node = HandlerFunctionGenerationOrchestrator(limits=_limits)
    assert node.handle(answer(run_request().correlation_id, "return 1")) == []


def test_an_unset_stored_limit_reads_as_none() -> None:
    assert overlay.load_limits(environ={}) is None


def test_an_answer_finds_its_run_through_another_instance() -> None:
    # The runtime constructs one instance per handler entry of the contract.
    first = HandlerFunctionGenerationOrchestrator(limits=_limits)
    second = HandlerFunctionGenerationOrchestrator(limits=_limits)
    sent = first.handle(run_request())
    task = next(e for e in sent if isinstance(e, ModelDelegationRequest))
    out = second.handle(answer(task.correlation_id, "return 1"))
    assert any(isinstance(e, ModelTestRunRequest) for e in out)
