# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A named test result counts only for the tests that were asked for (OMN-28662).

Both roads of a delegation, the bus-less port and the bus workflow, are driven
with an injected runner and an explicit response contract. A result whose list of
tests is not the requested list, order and repeats included, is not judged: the
gate reads it as named tests that never ran, never as a pass and never as a
failure of the answer.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import ModelDelegationNamedTests

from omnimarket.models.delegation.wire.model_named_test_run import ModelNamedTestRun
from omnimarket.models.delegation.wire.model_named_test_run_request import (
    EnumNamedTestRunStatus,
    ModelNamedTestFile,
    ModelNamedTestRunRequest,
    ModelNamedTestRunResult,
    ModelNamedTestSpec,
)
from omnimarket.models.delegation.wire.model_quality_gate import (
    NO_NAMED_TEST_RUN_REASON,
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as hw,
)
from omnimarket.nodes.node_delegation_orchestrator.models import (
    ModelDelegationCompleted,
    ModelDelegationRequest,
    ModelInferenceResponseData,
    ModelQualityGateIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from tests.unit.delegation.test_response_contract_adds_code_checks_omn26656 import (
    _ANSWER,
    _SCHEMA,
    _TEST_SOURCE,
    PROMPT,
    _effect_returning,
    _no_escalation,
    _routing,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]

_A = "test_add.py::test_add"
_B = "test_add.py::test_other"
_C = "test_add.py::test_unasked"
_REQUESTED = (_A, _A, _B)

_OTHER_LISTS = {
    "another_id": (_A, _A, _C),
    "a_part": (_A,),
    "one_more": (_A, _A, _B, _C),
    "another_order": (_A, _B, _A),
    "missing_repeat": (_A, _B),
    "extra_repeat": (_A, _A, _A, _B),
    "same_set_and_size_other_counts": (_A, _B, _B),
}

_Runner = Any


def _completed(
    test_ids: tuple[str, ...], failed: tuple[str, ...] = ()
) -> ModelNamedTestRunResult:
    return ModelNamedTestRunResult(
        status=EnumNamedTestRunStatus.COMPLETED,
        run=ModelNamedTestRun(
            test_ids=test_ids, failed_test_ids=failed, exit_code=int(bool(failed))
        ),
    )


def _returning(result: ModelNamedTestRunResult) -> _Runner:
    def _run(_request: ModelNamedTestRunRequest) -> ModelNamedTestRunResult:
        return result

    return _run


class _Seen:
    """What one road handed its gate, and what the gate decided."""

    def __init__(self) -> None:
        self.requested: bool | None = None
        self.run: ModelNamedTestRun | None = None
        self.verdict: ModelQualityGateResult | None = None
        self.completed = False


@pytest.fixture(autouse=True)
def _no_host_overlay_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)


def _local_road(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: _Runner
) -> _Seen:
    _no_escalation(monkeypatch)
    seen = _Seen()
    port = LocalDelegationDispatchPort(
        effect_handler=_effect_returning(_ANSWER),
        evidence_db_path=tmp_path / "d.sqlite",
        effect_process_boundary=False,
        named_test_runner=runner,
    )
    evaluate = port._evaluate_quality_gate

    async def _spy(**kwargs: Any) -> ModelQualityGateResult:
        seen.requested = kwargs["named_tests_requested"]
        seen.run = kwargs["named_test_run"]
        seen.verdict = await evaluate(**kwargs)
        return seen.verdict

    monkeypatch.setattr(port, "_evaluate_quality_gate", _spy)
    result = asyncio.run(
        port.dispatch(
            prompt=PROMPT,
            task_type="code_generation",
            correlation_id=uuid4(),
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=240,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
            response_contract=_SCHEMA,
            named_tests=ModelNamedTestSpec(
                answer_path="add_impl.py",
                test_ids=_REQUESTED,
                test_files=(
                    ModelNamedTestFile(path="test_add.py", content=_TEST_SOURCE),
                ),
            ),
        )
    )
    seen.completed = result["status"] == "completed"
    return seen


def _bus_road(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: _Runner
) -> _Seen:
    _no_escalation(monkeypatch)
    seen = _Seen()
    handler = hw.HandlerDelegationWorkflow(
        workflows={}, named_test_runner=cast(Any, runner)
    )
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt=PROMPT,
            task_type="code_generation",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
            response_contract=_SCHEMA,
            named_tests=ModelDelegationNamedTests.model_validate(
                {
                    "test_ids": list(_REQUESTED),
                    "answer_path": "add_impl.py",
                    "test_files": [{"path": "test_add.py", "content": _TEST_SOURCE}],
                }
            ),
        )
    )
    handler.handle_routing_decision(_routing(cid, "code_generation"))
    events = asyncio.run(
        handler.handle(
            ModelInferenceResponseData(
                correlation_id=cid,
                content=_ANSWER,
                model_used="fixture-model",
                latency_ms=10,
            )
        )
    )
    intent = next(e for e in events if isinstance(e, ModelQualityGateIntent))
    seen.requested = intent.payload.named_tests_requested
    seen.run = cast(Any, intent.payload.named_test_run)
    seen.verdict = HandlerQualityGateIntent().handle(intent)
    terminal = handler.handle_gate_result(seen.verdict)
    seen.completed = any(isinstance(e, ModelDelegationCompleted) for e in terminal)
    return seen


_ROADS = {"local": _local_road, "bus": _bus_road}


def _assert_not_judged(seen: _Seen) -> None:
    assert seen.requested is True, "the request's named tests were forgotten"
    assert seen.run is None, "a result for other tests reached the gate as evidence"
    assert seen.verdict is not None
    assert seen.verdict.passed is False, "a result for other tests passed the answer"
    assert NO_NAMED_TEST_RUN_REASON in seen.verdict.failure_reasons, (
        "the gate did not report insufficient evidence"
    )
    assert seen.completed is False, "the delegation completed on other tests"


@pytest.mark.parametrize("road", _ROADS)
@pytest.mark.parametrize("returned", _OTHER_LISTS)
def test_a_passing_result_for_another_list_is_not_judged(
    road: str, returned: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _returning(_completed(_OTHER_LISTS[returned]))
    _assert_not_judged(_ROADS[road](tmp_path, monkeypatch, runner))


@pytest.mark.parametrize("road", _ROADS)
def test_a_failed_result_for_other_tests_is_not_blamed_on_the_answer(
    road: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _returning(_completed((_C,), failed=(_C,)))
    seen = _ROADS[road](tmp_path, monkeypatch, runner)
    _assert_not_judged(seen)
    assert seen.verdict is not None
    assert not any("failed" in r and _C in r for r in seen.verdict.failure_reasons)


# -- controls: these hold before and after the comparison ----------------------


@pytest.mark.parametrize("road", _ROADS)
def test_a_matching_result_with_its_repeats_still_passes(
    road: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _ROADS[road](tmp_path, monkeypatch, _returning(_completed(_REQUESTED)))
    assert seen.run is not None
    assert seen.run.test_ids == _REQUESTED
    assert seen.verdict is not None
    assert seen.verdict.passed is True, "a matching result was refused"
    assert seen.completed is True


@pytest.mark.parametrize("road", _ROADS)
def test_a_matching_failure_is_still_judged_a_failure(
    road: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _returning(_completed(_REQUESTED, failed=(_B,)))
    seen = _ROADS[road](tmp_path, monkeypatch, runner)
    assert seen.run is not None
    assert seen.verdict is not None
    assert seen.verdict.passed is False
    assert NO_NAMED_TEST_RUN_REASON not in seen.verdict.failure_reasons
    assert seen.completed is False


@pytest.mark.parametrize("road", _ROADS)
def test_a_refused_run_is_still_no_evidence(
    road: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = ModelNamedTestRunResult(
        status=EnumNamedTestRunStatus.REFUSED, detail="no workspace"
    )
    _assert_not_judged(_ROADS[road](tmp_path, monkeypatch, _returning(refused)))


@pytest.mark.parametrize("road", _ROADS)
def test_the_default_runner_still_passes_a_matching_run(
    road: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No injected runner: the sandbox runs the requested tests, repeats included."""
    source = _TEST_SOURCE + "\n\ndef test_other():\n    assert add(1, 1) == 2\n"
    monkeypatch.setattr(f"{__name__}._TEST_SOURCE", source)
    monkeypatch.setattr(
        f"{__name__}._ANSWER",
        "### ANSWER\n```python\ndef add(a, b):\n    return a + b\n```",
    )
    monkeypatch.setattr(f"{__name__}._SCHEMA", None)
    seen = _ROADS[road](tmp_path, monkeypatch, None)
    assert seen.run is not None
    assert seen.run.test_ids == _REQUESTED
    assert seen.verdict is not None
    assert seen.verdict.passed is True, seen.verdict.failure_reasons
