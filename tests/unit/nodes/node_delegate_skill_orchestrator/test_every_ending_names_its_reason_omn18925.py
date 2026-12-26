# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: no path of the delegate skill handler ends a run without a reason.

Two walks. The first drives ``handle()`` into every refusing, raising and
failing path and reads the ending the caller gets: it must carry a typed cause
and words that say more than the stage. The second reads the node's source, so a
later path that builds a failed ending without naming both fails here before
anybody writes a case for it.
"""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = pytest.mark.unit

_NODE = Path(handler_delegate_skill.__file__).resolve().parents[1]


class _BlankError(Exception):
    """What an HTTP client raises on a cut connection: a type and no words."""


class _Port:
    """Answers with one result, or raises one error."""

    def __init__(self, outcome: dict[str, object] | BaseException) -> None:
        self._outcome = outcome

    async def dispatch(self, **_: Any) -> dict[str, object]:
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return dict(self._outcome)


class _HangingPort:
    async def dispatch(self, **_: Any) -> dict[str, object]:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def _attempt(**fields: object) -> dict[str, object]:
    return {
        "attempt_index": 0,
        "backend_id": "local-a",
        "model_id": "model-a",
        "tier": "local",
        "quality_gate_passed": False,
        **fields,
    }


#: Every result a dispatch port can end a run with, short of an accepted answer.
_RESULTS: dict[str, dict[str, object]] = {
    "failed-and-silent": {"status": "failed"},
    "timeout-and-silent": {"status": "timeout"},
    "completed-but-no-rung-accepted-and-silent": {
        "status": "completed",
        "content": "an answer",
        "quality_gate_passed": False,
        "attempts": [_attempt()],
        "attempts_count": 1,
    },
    "failed-with-a-cause-nobody-declares": {
        "status": "failed",
        "terminal_failure_cause": "gremlins",
        "error_message": "connection reset",
    },
    "unknown-status": {"status": "wandered-off"},
    "failed-with-a-silent-attempt": {
        "status": "failed",
        "attempts": [_attempt()],
        "attempts_count": 1,
    },
    "failed-and-only-the-attempt-says-why": {
        "status": "failed",
        "attempts": [_attempt(error_message="endpoint down")],
        "attempts_count": 1,
    },
    "failed-with-words": {"status": "failed", "error_message": "connection reset"},
}


def _silent_raise() -> object:
    raise _BlankError


def _refuses_budget(_task_type: str) -> object:
    raise ValueError("no execution budget for this task class")


def _budget(**fields: object) -> Callable[[str], object]:
    base: dict[str, object] = {
        "task_class_timeout_ceiling_seconds": 1,
        "terminal_delivery_margin_seconds": 1,
    }
    return lambda _task_type: SimpleNamespace(**(base | fields))


def _request(**fields: Any) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        **{
            "prompt": "write a test",
            "task_type": "test",
            "source": "claude-code",
            "correlation_id": uuid4(),
            **fields,
        }
    )


async def _end(
    port: object, request: ModelDelegateSkillRequest, *, claimed: bool = True
) -> object:
    claims = DelegationClaimPort(database=InmemoryDatabaseAdapter())
    handler = handler_delegate_skill.HandlerDelegateSkill(
        dispatch_port=cast(Any, port), idempotency_port=claims
    )
    if not claimed:
        return await handler.handle(request)
    envelope = ModelEventEnvelope[object](
        envelope_id=uuid4(),
        payload={},
        correlation_id=request.correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
    )
    with bind_dispatch_envelope(envelope):
        return await handler.handle(request)


def _assert_says_why(ending: object, *needles: str) -> None:
    assert isinstance(ending, ModelDelegateSkillFailed)
    assert ending.terminal_failure_cause is not None, "the ending names no cause"
    words = ending.error_message.split(" (stage reached:")[0].strip()
    assert words, "the ending has no words"
    assert "input_value" not in ending.error_message
    for needle in needles:
        assert needle in ending.error_message


@pytest.mark.parametrize("claimed", [True, False], ids=["bus", "direct"])
@pytest.mark.parametrize("name", sorted(_RESULTS))
async def test_every_result_a_port_can_return_ends_with_a_reason(
    name: str, claimed: bool
) -> None:
    _assert_says_why(await _end(_Port(_RESULTS[name]), _request(), claimed=claimed))


@pytest.mark.parametrize("claimed", [True, False], ids=["bus", "direct"])
@pytest.mark.parametrize(
    ("error", "needle"),
    [
        (_BlankError(), "_BlankError"),
        (ConnectionError(), "ConnectionError"),
        (RuntimeError("the store did not answer"), "the store did not answer"),
    ],
    ids=["no-words", "no-words-builtin", "words"],
)
async def test_every_error_a_port_can_raise_ends_with_a_reason(
    error: Exception, needle: str, claimed: bool
) -> None:
    _assert_says_why(await _end(_Port(error), _request(), claimed=claimed), needle)


async def test_an_ending_the_model_refuses_keeps_what_the_port_said() -> None:
    """Runs 08d09c35 and d1d7002f: the caller read a validation error only."""
    ending = await _end(
        _Port(
            {
                "status": "failed",
                "terminal_failure_cause": "provider_error",
                "error_message": "the model server went away",
                # Refused by the response model: a count below its own record.
                "attempts": [_attempt(), _attempt(attempt_index=1)],
                "attempts_count": 1,
            }
        ),
        _request(),
    )
    _assert_says_why(ending, "the model server went away")


@pytest.mark.parametrize("claimed", [True, False], ids=["bus", "direct"])
@pytest.mark.parametrize("path", ["budget-unread", "size-bound-silent"])
async def test_a_raise_before_dispatch_ends_as_a_refusal_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, path: str, claimed: bool
) -> None:
    if path == "budget-unread":
        monkeypatch.setattr(
            handler_delegate_skill,
            "resolve_task_class_execution_budget",
            _refuses_budget,
        )
        needle = "no execution budget"
    else:
        monkeypatch.setattr(
            handler_delegate_skill, "load_prompt_size_bound", _silent_raise
        )
        needle = "_BlankError"

    ending = await _end(_Port({}), _request(), claimed=claimed)

    _assert_says_why(ending, needle)
    assert isinstance(ending, ModelDelegateSkillFailed)
    assert ending.terminal_failure_cause is not None
    assert ending.terminal_failure_cause.value == "refused_before_dispatch"
    assert ending.attempts_count == 0


async def test_every_refusal_of_the_handler_names_its_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unused = _Port(AssertionError("a refused request reaches no port"))

    monkeypatch.setattr(
        handler_delegate_skill,
        "load_prompt_size_bound",
        lambda: SimpleNamespace(max_prompt_bytes=1),
    )
    _assert_says_why(await _end(unused, _request()), "prompt_exceeds_size_bound:")
    monkeypatch.undo()

    monkeypatch.setattr(
        handler_delegate_skill, "resolve_task_class_execution_budget", _budget()
    )
    _assert_says_why(
        await _end(
            unused, _request(published_at=datetime.now(UTC) - timedelta(seconds=60))
        ),
        "queue_budget_exhausted:",
    )
    _assert_says_why(
        await _end(unused, _request(requested_timeout_seconds=600)),
        "timeout_exceeds_task_class_ceiling:",
    )


async def test_a_run_out_of_time_names_its_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        handler_delegate_skill, "resolve_task_class_execution_budget", _budget()
    )
    _assert_says_why(await _end(_HangingPort(), _request()), "budget of 1s")


def test_every_failed_ending_in_the_node_is_built_with_a_cause_and_words() -> None:
    silent: list[str] = []
    seen = 0
    for path in sorted(_NODE.rglob("*.py")):
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "ModelDelegateSkillFailed"
            ):
                continue
            seen += 1
            named = {keyword.arg for keyword in call.keywords}
            if missing := {"error_message", "terminal_failure_cause"} - named:
                silent.append(
                    f"{path.relative_to(_NODE)}:{call.lineno} {sorted(missing)}"
                )
    assert seen, "the walk found no ending to read"
    assert silent == []
