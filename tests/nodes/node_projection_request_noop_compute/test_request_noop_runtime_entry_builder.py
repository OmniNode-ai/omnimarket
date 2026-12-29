# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28681 AC2: more deliveries through the delegation writer's real entry.

Written by the builder of the writer's call, beside the checks written apart from
it. ``DelegationProjectionWriter.handle`` runs on its real delivery host; the
database connection is a stand-in and the provider is registered by the plugin
found through its installed entry point. Each delivery is read back through the
runtime's own reader of the declared reason.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import threading
from collections.abc import Iterator
from importlib.metadata import entry_points
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.resolver.model_handler_resolver_context import (
    ModelHandlerResolverContext,
)
from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig
from omnibase_core.services.service_handler_resolver import ServiceHandlerResolver
from omnibase_infra.handlers.projection_noop_classification import (
    read_attested_noop_reason,
)

from omnimarket.enums.enum_projection_noop_reason import EnumProjectionNoopReason
from omnimarket.models.model_projection_request_noop import (
    ModelProjectionRequestNoopComputeRequest,
    ModelProjectionRequestNoopComputeResult,
    ModelRequestNoopAnswer,
    ModelRequestNoopFacts,
    ModelRequestNoopFailure,
    ModelRequestNoopFields,
)
from omnimarket.nodes.node_projection_delegation.handlers import (
    handler_runtime_writer as writer_module,
)
from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    CLOUD_RUN_PROMPTS,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
    ModelProjectionResult,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
    HandlerCloudRunPrompt,
)
from omnimarket.nodes.node_projection_request_noop_compute.handlers.handler_projection_request_noop_compute import (
    HandlerProjectionRequestNoopCompute,
    PluginProjectionRequestNoop,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import BaseProjectionRunner
from omnimarket.protocols.protocol_projection_request_noop import (
    ProtocolProjectionRequestNoop,
)

pytestmark = pytest.mark.unit

_REQUEST_TOPIC = "onex.cmd.omnibase-infra.delegation-request.v1"
_COMPLETED_TOPIC = "onex.evt.omnibase-infra.delegation-completed.v1"
_FAILED_TOPIC = "onex.evt.omnibase-infra.delegation-failed.v1"
_TENANT = "00000000-0000-4000-8000-000000028681"
_PROMPT = "a prompt that must not travel 7f3a"


@pytest.fixture(autouse=True)
def _no_database(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    async def connect(self: BaseProjectionRunner) -> None:
        db = AsyncMock()
        db.execute = AsyncMock(return_value=[])
        db.fetchval = AsyncMock(return_value=UUID(_TENANT))
        self._db = db

    async def close(self: BaseProjectionRunner) -> None:
        return None

    monkeypatch.delenv("KAFKA_BOOTSTRAP_SERVERS", raising=False)
    monkeypatch.setattr(BaseProjectionRunner, "_connect_standalone_databases", connect)
    monkeypatch.setattr(BaseProjectionRunner, "_close_standalone_databases", close)
    CLOUD_RUN_PROMPTS.clear()
    yield
    CLOUD_RUN_PROMPTS.clear()


def _config(container: ModelONEXContainer) -> ModelDomainPluginConfig:
    return ModelDomainPluginConfig(
        container=container,
        event_bus=None,
        correlation_id=uuid4(),
        input_topic="",
        output_topic="",
        consumer_group="",
    )


def _wired_container() -> ModelONEXContainer:
    """A container in which the plugin of the installed entry point registered."""
    container = ModelONEXContainer(enable_service_registry=True)
    (found,) = entry_points(group="onex.domain_plugins", name="projection_request_noop")
    result = asyncio.run(found.load()().wire_handlers(_config(container)))
    assert result.success
    return container


def _resolved_writer(container: ModelONEXContainer) -> DelegationProjectionWriter:
    """The writer as the runtime builds it, through the real resolver."""
    resolution = ServiceHandlerResolver().resolve(
        ModelHandlerResolverContext(
            handler_cls=DelegationProjectionWriter,
            handler_module=DelegationProjectionWriter.__module__,
            handler_name=DelegationProjectionWriter.__name__,
            contract_name="node_projection_delegation",
            node_name="node_projection_delegation",
            container=container,
        )
    )
    built = resolution.handler_instance
    assert isinstance(built, DelegationProjectionWriter)
    return built


@pytest.fixture
def writer() -> Iterator[DelegationProjectionWriter]:
    built = _resolved_writer(_wired_container())
    yield built
    built.close()


def _request(**over: Any) -> dict[str, Any]:
    command: dict[str, Any] = {
        "prompt": _PROMPT,
        "task_type": "document",
        "correlation_id": str(uuid4()),
        "tenant_id": _TENANT,
    }
    command.update(over)
    return {key: value for key, value in command.items() if value is not None}


def _deliver(
    writer: DelegationProjectionWriter, topic: str, payload: dict[str, Any]
) -> dict[str, Any]:
    return writer.handle({**payload, "_topic": topic, "_partition": 0, "_offset": 1})


def _reason(result: dict[str, Any]) -> object:
    reason = read_attested_noop_reason(result, topic=_REQUEST_TOPIC)
    return None if reason is None else reason.value


def _skipped(result: dict[str, Any]) -> None:
    assert result == {"projected": False, "projection_noop_reason": "skipped"}
    assert type(result["projection_noop_reason"]) is str
    assert _reason(result) == "skipped"


def _nothing_said(result: dict[str, Any]) -> None:
    assert result == {"projected": False}
    assert _reason(result) is None


def test_the_same_request_twice_is_skipped_twice(
    writer: DelegationProjectionWriter,
) -> None:
    command = _request()
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))


def test_a_tenant_only_on_the_envelope_is_skipped(
    writer: DelegationProjectionWriter,
) -> None:
    command = _request(tenant_id=None, _tenant_id=_TENANT)
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))


@pytest.mark.parametrize(
    "over",
    [
        {"tenant_id": None},
        {"correlation_id": None},
        {"correlation_id": None, "run_id": "a-run"},
        {"correlation_id": "   "},
        {"correlation_id": 7},
        {"prompt": None},
        {"prompt": "  "},
        {"prompt": 7},
    ],
    ids=[
        "no-tenant",
        "no-correlation",
        "run-id-only",
        "blank-correlation",
        "non-text-correlation",
        "no-prompt",
        "blank-prompt",
        "non-text-prompt",
    ],
)
def test_a_request_that_lacks_a_fact_carries_no_reason(
    writer: DelegationProjectionWriter, over: dict[str, Any]
) -> None:
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, _request(**over)))


@pytest.mark.parametrize("prompt", [None, "  ", 7], ids=["absent", "blank", "number"])
def test_an_older_hold_of_the_run_does_not_count_as_held(
    writer: DelegationProjectionWriter, prompt: object
) -> None:
    command = _request()
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    again = {**command, "prompt": prompt}
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, again))


def test_a_prompt_too_large_to_hold_carries_no_reason(
    writer: DelegationProjectionWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    command = _request()
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    monkeypatch.setattr(CLOUD_RUN_PROMPTS, "_max_chars", len(_PROMPT))
    larger = {**command, "prompt": _PROMPT + " and more"}
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, larger))
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, {**larger, "correlation_id": "b"}))


def test_a_prompt_the_bounds_drop_at_once_carries_no_reason(
    writer: DelegationProjectionWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(CLOUD_RUN_PROMPTS, "_max_entries", 0)
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, _request()))


@pytest.mark.parametrize("fails", [False, True], ids=["slug-resolved", "resolver-down"])
def test_a_slug_tenant_is_held_resolved_or_as_it_is_spelled(
    writer: DelegationProjectionWriter,
    monkeypatch: pytest.MonkeyPatch,
    fails: bool,
) -> None:
    async def resolve(self: DelegationProjectionRunner, *_a: object) -> str:
        if fails:
            raise RuntimeError("registry down")
        return _TENANT

    monkeypatch.setattr(
        DelegationProjectionRunner, "_resolve_write_tenant_uuid", resolve
    )
    command = _request(tenant_id="a-slug")
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    held_under = "a-slug" if fails else _TENANT
    assert CLOUD_RUN_PROMPTS.get(held_under, command["correlation_id"]) == _PROMPT


@pytest.mark.parametrize("topic", [_COMPLETED_TOPIC, _FAILED_TOPIC])
def test_a_terminal_that_writes_nothing_carries_no_reason(
    writer: DelegationProjectionWriter,
    monkeypatch: pytest.MonkeyPatch,
    topic: str,
) -> None:
    async def nothing(self: DelegationProjectionRunner, *_a: object) -> bool:
        return False

    command = _request()
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    monkeypatch.setattr(DelegationProjectionRunner, "project_event", nothing)
    terminal = {"correlation_id": command["correlation_id"], "tenant_id": _TENANT}
    _nothing_said(_deliver(writer, topic, terminal))


def test_a_boundary_failure_terminal_carries_no_reason(
    writer: DelegationProjectionWriter,
) -> None:
    _skipped(_deliver(writer, _REQUEST_TOPIC, _request()))
    terminal = {
        "correlation_id": str(uuid4()),
        "status": "failed",
        "failure_code": "ONEX_CORE_095",
        "failure_reason": "handler refused the command",
    }
    result = _deliver(writer, _FAILED_TOPIC, terminal)
    assert result == {"projected": True}
    assert _reason(result) is None


def test_after_an_exception_the_next_delivery_reads_only_its_own_facts(
    writer: DelegationProjectionWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = HandlerCloudRunPrompt.project_event
    plain = DelegationProjectionRunner.project_event
    calls: list[str] = []

    async def capture_then_raise(self: HandlerCloudRunPrompt, *args: Any) -> bool:
        await real(self, *args)
        calls.append("raised")
        raise RuntimeError("after the capture")

    async def nothing(self: DelegationProjectionRunner, *_a: object) -> bool:
        return False

    monkeypatch.setattr(HandlerCloudRunPrompt, "project_event", capture_then_raise)
    with pytest.raises(RuntimeError, match="after the capture"):
        _deliver(writer, _REQUEST_TOPIC, _request())
    assert calls == ["raised"]
    monkeypatch.setattr(HandlerCloudRunPrompt, "project_event", real)
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, _request(tenant_id=None)))
    monkeypatch.setattr(DelegationProjectionRunner, "project_event", nothing)
    _nothing_said(_deliver(writer, _COMPLETED_TOPIC, {"correlation_id": str(uuid4())}))
    monkeypatch.setattr(DelegationProjectionRunner, "project_event", plain)


def test_two_deliveries_at_once_each_get_their_own_answer(
    writer: DelegationProjectionWriter,
) -> None:
    # Both deliveries finish on the loop before either thread reads its answer.
    both_done = threading.Barrier(2, timeout=30)
    real_deliver = writer._host.deliver

    def deliver_then_wait(*args: Any) -> bool:
        projected = real_deliver(*args)
        both_done.wait()
        return projected

    writer._host.deliver = deliver_then_wait  # instance attribute, this writer only
    for first, second in (({}, {"tenant_id": None}), ({"tenant_id": None}, {})):
        results: dict[str, dict[str, Any]] = {}

        def run(
            name: str, over: dict[str, Any], into: dict[str, dict[str, Any]]
        ) -> None:
            into[name] = _deliver(writer, _REQUEST_TOPIC, _request(**over))

        threads = [
            threading.Thread(target=run, args=("first", first, results)),
            threading.Thread(target=run, args=("second", second, results)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        for name, over in (("first", first), ("second", second)):
            (_nothing_said if over else _skipped)(results[name])


def test_no_prompt_text_reaches_an_answer_or_a_log(
    writer: DelegationProjectionWriter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    results = [
        _deliver(writer, _REQUEST_TOPIC, _request()),
        _deliver(writer, _REQUEST_TOPIC, _request(tenant_id=None)),
        _deliver(writer, _REQUEST_TOPIC, _request(correlation_id=None)),
    ]
    assert _PROMPT not in json.dumps(results)
    assert _PROMPT not in caplog.text
    assert all(_PROMPT not in str(record.__dict__) for record in caplog.records)


class _Raising:
    def handle(self, request: object) -> object:
        raise RuntimeError(f"provider failed on {_PROMPT}")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "ProtocolProjectionRequestNoop" in record.getMessage()
    ]


def _assert_one_plain_warning(caplog: pytest.LogCaptureFixture) -> None:
    assert len(_warnings(caplog)) == 1
    assert _PROMPT not in caplog.text


def test_without_a_provider_the_answer_is_as_before_and_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    built = _resolved_writer(ModelONEXContainer(enable_service_registry=True))
    try:
        _nothing_said(_deliver(built, _REQUEST_TOPIC, _request()))
        _assert_one_plain_warning(caplog)
    finally:
        built.close()


@pytest.mark.parametrize("fault", ["registry-raises", "no-provider", "provider-raises"])
def test_a_failing_look_up_or_provider_loses_no_delivery(
    writer: DelegationProjectionWriter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
) -> None:
    def look_up(self: ModelONEXContainer, *_a: object) -> object:
        if fault == "registry-raises":
            raise RuntimeError(f"registry failed on {_PROMPT}")
        return None if fault == "no-provider" else _Raising()

    real = ModelONEXContainer.get_service
    monkeypatch.setattr(ModelONEXContainer, "get_service", look_up)
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, _request()))
    _assert_one_plain_warning(caplog)
    monkeypatch.setattr(ModelONEXContainer, "get_service", real)
    _skipped(_deliver(writer, _REQUEST_TOPIC, _request()))


def test_a_failed_registration_fails_alone_and_the_writer_still_answers(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    container = ModelONEXContainer(enable_service_registry=True)
    registry = container.service_registry
    assert registry is not None
    real = type(registry).register_instance

    async def refuse(self: object, interface: type, *args: Any, **kwargs: Any) -> Any:
        if interface is ProtocolProjectionRequestNoop:
            raise RuntimeError("refused")
        return await real(self, interface, *args, **kwargs)

    monkeypatch.setattr(type(registry), "register_instance", refuse)
    failed = asyncio.run(
        PluginProjectionRequestNoop().wire_handlers(_config(container))
    )
    assert not failed.success
    (other,) = entry_points(group="onex.domain_plugins", name="code_entity_repository")
    assert asyncio.run(other.load()().wire_handlers(_config(container))).success
    built = _resolved_writer(container)
    try:
        caplog.clear()
        _nothing_said(_deliver(built, _REQUEST_TOPIC, _request()))
        _assert_one_plain_warning(caplog)
    finally:
        built.close()


def test_the_provider_is_the_node_handler() -> None:
    service = _wired_container().get_service(ProtocolProjectionRequestNoop)
    assert type(service) is HandlerProjectionRequestNoopCompute


def test_the_synchronous_writer_still_returns_its_own_result_for_a_request() -> None:
    db = InmemoryDatabaseAdapter()
    command = _request()
    result = HandlerProjectionDelegation().handle(
        {**command, "_event_type": _REQUEST_TOPIC, "_db": db}
    )
    assert result == ModelProjectionResult().model_dump(mode="json")
    assert CLOUD_RUN_PROMPTS.get(_TENANT, command["correlation_id"]) == _PROMPT


class _Recording:
    """The node's own decision, keeping the facts of every time it is asked."""

    def __init__(self) -> None:
        self.asked: list[ModelRequestNoopFacts] = []

    def handle(
        self, request: ModelProjectionRequestNoopComputeRequest
    ) -> ModelProjectionRequestNoopComputeResult:
        self.asked.append(request.facts)
        return HandlerProjectionRequestNoopCompute().handle(request)


@pytest.fixture
def recorded() -> Iterator[tuple[DelegationProjectionWriter, _Recording]]:
    """A writer whose container holds a recording decision service."""
    spy = _Recording()
    container = ModelONEXContainer(enable_service_registry=True)
    registry = container.service_registry
    assert registry is not None
    # Typed as a plain class, as the writer does: a protocol is abstract.
    interface: type = ProtocolProjectionRequestNoop
    asyncio.run(registry.register_instance(interface, spy))
    built = _resolved_writer(container)
    yield built, spy
    built.close()


def _capture_then_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every delivery fail after the runner has captured the request."""
    real = HandlerCloudRunPrompt.project_event

    async def raising(self: HandlerCloudRunPrompt, *args: Any) -> bool:
        await real(self, *args)
        raise RuntimeError("after the capture")

    monkeypatch.setattr(HandlerCloudRunPrompt, "project_event", raising)


def test_a_request_the_runner_reports_as_written_carries_no_reason(
    writer: DelegationProjectionWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Reason: "wrote nothing" is what the runner answered, never assumed for a
    # request. Today's runner answers False for every request, so the stand-in
    # that answers True is the only way to reach this.
    real = HandlerCloudRunPrompt.project_event

    async def capture_then_written(self: HandlerCloudRunPrompt, *args: Any) -> bool:
        await real(self, *args)
        return True

    monkeypatch.setattr(HandlerCloudRunPrompt, "project_event", capture_then_written)
    assert _deliver(writer, _REQUEST_TOPIC, _request()) == {"projected": True}


@pytest.mark.parametrize("failing", ["look-up", "call"])
def test_the_fallback_answers_when_the_look_up_or_the_call_fails(
    writer: DelegationProjectionWriter,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
) -> None:
    # Reason: both are "the decision gave no answer", so both publish what the
    # one fallback says; a marked fallback shows whether it was asked.
    def marked(failure: ModelRequestNoopFailure) -> ModelRequestNoopAnswer:
        return ModelRequestNoopAnswer(
            fields=ModelRequestNoopFields(reason=EnumProjectionNoopReason.SKIPPED),
            log_error_type=True,
        )

    def look_up(self: ModelONEXContainer, *_a: object) -> object:
        if failing == "look-up":
            raise RuntimeError("registry down")
        return _Raising()

    monkeypatch.setattr(writer_module, "unavailable_request_noop", marked)
    monkeypatch.setattr(ModelONEXContainer, "get_service", look_up)
    _skipped(_deliver(writer, _REQUEST_TOPIC, _request()))


def test_each_request_delivery_asks_the_decision_exactly_once(
    recorded: tuple[DelegationProjectionWriter, _Recording],
) -> None:
    # Reason: one delivery, one decision; a second ask could answer differently.
    writer, spy = recorded
    command = _request()
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    assert len(spy.asked) == 1
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    assert len(spy.asked) == 2


@pytest.mark.parametrize(
    ("tenant", "has_tenant"), [(_TENANT, True), (None, False)], ids=["held", "none"]
)
def test_the_decision_is_given_the_facts_of_the_delivery_unchanged(
    recorded: tuple[DelegationProjectionWriter, _Recording],
    tenant: str | None,
    has_tenant: bool,
) -> None:
    # Reason: the decision can only be right about the facts that are true.
    writer, spy = recorded
    _deliver(writer, _REQUEST_TOPIC, _request(tenant_id=tenant))
    assert spy.asked == [
        ModelRequestNoopFacts(
            is_request=True,
            projected=False,
            has_tenant=has_tenant,
            has_run_id=True,
            has_prompt=True,
            held=has_tenant,
        )
    ]


@pytest.mark.parametrize("prompt", [None, "  ", 7], ids=["absent", "blank", "number"])
def test_a_request_without_a_prompt_text_is_not_said_to_have_one(
    recorded: tuple[DelegationProjectionWriter, _Recording], prompt: object
) -> None:
    # Reason: a blank or a number is a request that lacks its prompt.
    writer, spy = recorded
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, _request(prompt=prompt)))
    assert [facts.has_prompt for facts in spy.asked] == [False]


def test_the_prompt_is_held_exactly_as_it_was_sent(
    writer: DelegationProjectionWriter,
) -> None:
    # Reason: the terminal row is given the held text, which dev keeps unaltered.
    sent = f"  \n{_PROMPT}\n  "
    command = _request(prompt=sent)
    _skipped(_deliver(writer, _REQUEST_TOPIC, command))
    assert CLOUD_RUN_PROMPTS.get(_TENANT, command["correlation_id"]) == sent


@pytest.mark.parametrize("failing", ["look-up", "call"])
def test_the_prompt_stays_held_when_the_decision_gives_no_answer(
    writer: DelegationProjectionWriter,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
) -> None:
    # Reason: holding the prompt is dev's behaviour and does not wait on a label.
    def look_up(self: ModelONEXContainer, *_a: object) -> object:
        if failing == "look-up":
            raise RuntimeError("registry down")
        return _Raising()

    monkeypatch.setattr(ModelONEXContainer, "get_service", look_up)
    command = _request()
    _nothing_said(_deliver(writer, _REQUEST_TOPIC, command))
    assert CLOUD_RUN_PROMPTS.get(_TENANT, command["correlation_id"]) == _PROMPT


def test_the_prompt_stays_held_when_the_delivery_fails_after_the_capture(
    writer: DelegationProjectionWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Reason: the command is redelivered or its terminal still arrives, and dev
    # keeps what it held.
    _capture_then_raise(monkeypatch)
    command = _request()
    with pytest.raises(RuntimeError, match="after the capture"):
        _deliver(writer, _REQUEST_TOPIC, command)
    assert CLOUD_RUN_PROMPTS.get(_TENANT, command["correlation_id"]) == _PROMPT


def test_only_a_request_delivery_looks_the_decision_up(
    writer: DelegationProjectionWriter, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Reason: every other delivery is left as dev leaves it, decision untouched.
    looked_up: list[object] = []
    real = ModelONEXContainer.get_service

    def counting(self: ModelONEXContainer, wanted: type, *args: Any) -> object:
        looked_up.append(wanted)
        return real(self, wanted, *args)

    async def nothing(self: DelegationProjectionRunner, *_a: object) -> bool:
        return False

    monkeypatch.setattr(ModelONEXContainer, "get_service", counting)
    boundary = {
        "correlation_id": str(uuid4()),
        "status": "failed",
        "failure_code": "ONEX_CORE_095",
        "failure_reason": "handler refused the command",
    }
    assert _deliver(writer, _FAILED_TOPIC, boundary) == {"projected": True}
    with monkeypatch.context() as inner:
        inner.setattr(DelegationProjectionRunner, "project_event", nothing)
        for topic in (_COMPLETED_TOPIC, _FAILED_TOPIC):
            terminal = {"correlation_id": str(uuid4()), "tenant_id": _TENANT}
            _nothing_said(_deliver(writer, topic, terminal))
    assert looked_up == []
    _skipped(_deliver(writer, _REQUEST_TOPIC, _request()))
    assert looked_up == [ProtocolProjectionRequestNoop]


@pytest.mark.parametrize("raises", [False, True], ids=["returns", "raises"])
def test_a_delivery_leaves_no_slot_behind_in_its_callers_context(
    writer: DelegationProjectionWriter,
    monkeypatch: pytest.MonkeyPatch,
    raises: bool,
) -> None:
    # Reason: what one delivery captured belongs to that delivery alone. No
    # answer or row shows a leftover slot, so the variable itself is read.
    if raises:
        _capture_then_raise(monkeypatch)
    caller = contextvars.Context()
    if raises:
        with pytest.raises(RuntimeError, match="after the capture"):
            caller.run(_deliver, writer, _REQUEST_TOPIC, _request())
    else:
        _skipped(caller.run(_deliver, writer, _REQUEST_TOPIC, _request()))
    assert caller.run(writer_module._CAPTURED.get) is None
