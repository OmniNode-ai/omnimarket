# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28255: every failed terminal of the delegate skill carries the whole prompt.

Each refusal and failure path of the real handler and the real reaper is driven
with a recording or raising dispatch port on in-memory storage, and both failed
publishes of the real in-process port are driven on a temporary sqlite store; no
provider or broker.
"""

from __future__ import annotations

import ast
import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.errors import ProtocolConfigurationError
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.container.container_terminal_topics import (
    TERMINAL_TOPICS,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
    handler_delegation_reaper,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    ProtocolDelegationDispatchPort,
    _request_reap_context,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_reaper import (
    HandlerDelegationReaper,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.probe_admission import (
    ProbeAdmission,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_prompt_size_bound import (
    load_prompt_size_bound,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from tests.unit.nodes.node_delegate_skill_orchestrator.test_local_dispatch_escalation_omn13849 import (
    _install_ladder,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_routing_refusal_publishes_a_terminal_omn19919 import (
    _RecordingPublisher,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_routing_refusal_publishes_a_terminal_omn19919 import (
    clean_install as clean_install,
)

pytestmark = pytest.mark.unit

# Long, multi-line and non-ASCII, so a truncated or re-encoded copy differs.
_PROMPT = "Write pytest unit tests for normalize_status.\n" + "línea ✓\n" * 500


class _RaisingPort:
    """A dispatch port that ends every run by raising ``error``."""

    def __init__(self, error: BaseException) -> None:
        self.error = error

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        raise self.error


def _handler(error: BaseException | None = None, **kwargs: Any) -> HandlerDelegateSkill:
    port = _RaisingPort(error or RuntimeError("no provider in this test"))
    return HandlerDelegateSkill(
        dispatch_port=cast(ProtocolDelegationDispatchPort, port), **kwargs
    )


def _request(**overrides: Any) -> ModelDelegateSkillRequest:
    fields: dict[str, Any] = {
        "prompt": _PROMPT,
        "task_type": "test",
        "source": "codex",
        "correlation_id": uuid4(),
    }
    return ModelDelegateSkillRequest(**(fields | overrides))


def _assert_carries_prompt(
    terminal: object, request: ModelDelegateSkillRequest, *, error: str = ""
) -> None:
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert error in (terminal.error_message or "")
    # Read the serialized form, which is what the failed topic carries.
    assert terminal.model_dump(mode="json")["prompt_text"] == request.prompt


async def test_probe_not_admitted_carries_prompt() -> None:
    handler = _handler(probe_admission=ProbeAdmission(min_interval_seconds=300))
    request = _request(
        source="claude-code",
        provenance={
            "source": "claude-code",
            "source_surface": "readiness_probe",
            "traffic_class": "synthetic",
        },
    )
    await handler.handle(request)
    second = await handler.handle(request)
    _assert_carries_prompt(second, request, error="reason=")


async def test_timeout_above_ceiling_carries_prompt() -> None:
    request = _request(requested_timeout_seconds=3600)
    terminal = await _handler().handle(request)
    _assert_carries_prompt(
        terminal, request, error="timeout_exceeds_task_class_ceiling"
    )


async def test_prompt_over_size_bound_carries_prompt() -> None:
    bound = load_prompt_size_bound().max_prompt_bytes
    request = _request(prompt="x" * (bound + 1))
    terminal = await _handler().handle(request)
    _assert_carries_prompt(terminal, request, error="prompt_exceeds_size_bound")


async def test_queue_budget_exhausted_carries_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handler_delegate_skill, "_remaining_execution_ms", lambda *_: 0)
    request = _request()
    terminal = await _handler().handle(request)
    _assert_carries_prompt(
        terminal, request, error=handler_delegate_skill.QUEUE_BUDGET_EXHAUSTED
    )


@pytest.mark.parametrize(
    ("raised", "error"),
    [
        (asyncio.CancelledError(), "shut down"),
        (RuntimeError("boom"), "boom"),
        (TimeoutError(), "execution budget"),
    ],
    ids=["runtime_shutdown", "dispatch_exception", "budget_timeout"],
)
async def test_dispatch_failure_carries_prompt(
    raised: BaseException, error: str
) -> None:
    request = _request()
    terminal = await _handler(raised).handle(request)
    _assert_carries_prompt(terminal, request, error=error)


def _delivery(correlation_id: UUID) -> ModelEventEnvelope[object]:
    return ModelEventEnvelope[object](
        envelope_id=uuid4(),
        payload={},
        correlation_id=correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
        source_tool="omn28255-test",
    )


async def test_correlation_reused_by_different_command_carries_prompt() -> None:
    handler = _handler(
        idempotency_port=DelegationClaimPort(database=InmemoryDatabaseAdapter())
    )
    first = _request(prompt="the first command")
    second = _request(correlation_id=first.correlation_id)
    with bind_dispatch_envelope(_delivery(first.correlation_id)):
        await handler.handle(first)
    with bind_dispatch_envelope(_delivery(second.correlation_id)):
        terminal = await handler.handle(second)
    _assert_carries_prompt(
        terminal, second, error="correlation_reused_by_different_command"
    )


async def test_reaped_command_carries_prompt() -> None:
    port = DelegationClaimPort(database=InmemoryDatabaseAdapter())
    request = _request()
    context = _request_reap_context(request)
    assert context is not None
    assert port.claim(
        delivery_id=uuid4(),
        correlation_id=request.correlation_id,
        reap_context=context,
    ).won
    now = context.deadline_at + timedelta(seconds=1)
    output = await HandlerDelegationReaper(port=port).handle(
        ModelRuntimeTick(
            now=now,
            tick_id=uuid4(),
            correlation_id=uuid4(),
            sequence_number=1,
            scheduled_at=now,
            scheduler_id="omn28255-test",
            tick_interval_ms=1000,
        )
    )
    assert output is not None
    _assert_carries_prompt(output.events[0], request, error="delegation reaper")


def _local_port(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    calls: list[str],
) -> tuple[LocalDelegationDispatchPort, _RecordingPublisher]:
    """The real in-process port, with a failing provider and a recording publisher."""

    def unavailable(
        request: ModelLlmDelegationCallRequest,
    ) -> ModelLlmDelegationCallResult:
        calls.append(request.model_tier)
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=False,
            failure_class=EnumDelegationFailureClass.MODEL_UNAVAILABLE,
            error_message="connection refused",
        )

    port = LocalDelegationDispatchPort(
        effect_handler=unavailable,
        evidence_db_path=tmp_path / "evidence.sqlite",
        effect_process_boundary=False,
    )
    publisher = _RecordingPublisher()
    monkeypatch.setattr(port, "_terminal_publisher", publisher)
    return port, publisher


async def _dispatch_local(port: LocalDelegationDispatchPort) -> None:
    await port.dispatch(
        prompt=_PROMPT,
        task_type="research",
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
    )


def _assert_published_failure_carries_prompt(publisher: _RecordingPublisher) -> None:
    (published,) = publisher.published
    assert published["topic"] == TERMINAL_TOPICS.handle(success=False)
    assert published["payload"]["prompt_text"] == _PROMPT


async def test_local_run_failure_publish_carries_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every rung fails: the port publishes the failed terminal of a run it made."""
    _install_ladder(monkeypatch, max_escalations=2)
    calls: list[str] = []
    port, publisher = _local_port(tmp_path, monkeypatch, calls)
    await _dispatch_local(port)
    assert calls
    _assert_published_failure_carries_prompt(publisher)


@pytest.mark.usefixtures("clean_install")
async def test_local_refusal_publish_carries_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No local model is declared: the port publishes a refusal before any rung."""
    calls: list[str] = []
    port, publisher = _local_port(tmp_path, monkeypatch, calls)
    with pytest.raises(ProtocolConfigurationError, match="No local model is declared"):
        await _dispatch_local(port)
    assert calls == []
    _assert_published_failure_carries_prompt(publisher)


@pytest.mark.parametrize(
    "module",
    [handler_delegate_skill, handler_delegation_reaper],
    ids=["delegate_skill", "reaper"],
)
def test_every_direct_failed_terminal_sets_prompt_text(module: Any) -> None:
    """A failed path added later cannot leave the prompt out unnoticed."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", "") == "ModelDelegateSkillFailed"
    ]
    assert calls
    missing = [
        call.lineno
        for call in calls
        if "prompt_text" not in {keyword.arg for keyword in call.keywords}
    ]
    assert missing == []
