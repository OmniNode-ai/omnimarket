# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28681 AC2: what the writer does when the decision gives no answer.

Each delivery goes through ``DelegationProjectionWriter.handle``. The fallback is
spied on where the writer's own file defines it, so the fact record it was given
is what the writer observed: the stage reached and the class of the error.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.model_projection_request_noop import (
    ModelRequestNoopFields,
)
from omnimarket.nodes.node_projection_delegation.handlers import (
    handler_runtime_writer as writer_module,
)
from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    CLOUD_RUN_PROMPTS,
)
from omnimarket.projection.runner import BaseProjectionRunner
from omnimarket.protocols.protocol_projection_request_noop import (
    ProtocolProjectionRequestNoop,
)

pytestmark = pytest.mark.unit

_REQUEST_TOPIC = "onex.cmd.omnibase-infra.delegation-request.v1"
_TENANT = "00000000-0000-4000-8000-000000028681"
_PROMPT = "a prompt that must not travel 7f3a"
_NOTHING = {"projected": False}


class _CannotError(Exception):
    """An error whose text carries the request, as a real one can."""


def _cannot(*_args: object, **_kwargs: object) -> Any:
    raise _CannotError(f"failed on {_PROMPT}")


class _CallFails:
    handle = staticmethod(_cannot)


class _AnswerCannotBeTakenOut:
    class _Result:
        request_noop = property(_cannot)

    def handle(self, request: object) -> object:
        return self._Result()


class _FieldsCannotBePublished:
    def handle(self, request: object) -> object:
        return SimpleNamespace(request_noop=SimpleNamespace(model_dump=_cannot))


@pytest.fixture
def container() -> ModelONEXContainer:
    return ModelONEXContainer(enable_service_registry=True)


@pytest.fixture
def writer(
    container: ModelONEXContainer, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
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
    built = writer_module.DelegationProjectionWriter(container)
    yield built
    built.close()
    CLOUD_RUN_PROMPTS.clear()


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every fact record the writer hands the real fallback."""
    seen: list[Any] = []
    real = writer_module.unavailable_request_noop

    def spy(failure: Any) -> Any:
        seen.append(failure)
        return real(failure)

    monkeypatch.setattr(writer_module, "unavailable_request_noop", spy)
    return seen


def _provide(container: ModelONEXContainer, service: object) -> None:
    registry = container.service_registry
    assert registry is not None
    interface: type = ProtocolProjectionRequestNoop
    asyncio.run(registry.register_instance(interface, service))


def _deliver(writer: Any) -> dict[str, Any]:
    command = {
        "prompt": _PROMPT,
        "task_type": "document",
        "correlation_id": str(uuid4()),
        "tenant_id": _TENANT,
        "_topic": _REQUEST_TOPIC,
        "_partition": 0,
        "_offset": 1,
    }
    result: dict[str, Any] = writer.handle(command)
    return result


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "ProtocolProjectionRequestNoop" in record.getMessage()
    ]


@pytest.mark.parametrize(
    ("service", "stage", "error"),
    [
        (None, "look_up", None),
        (_CallFails(), "call", "_CannotError"),
        (_AnswerCannotBeTakenOut(), "result", "_CannotError"),
        (_FieldsCannotBePublished(), "result", "_CannotError"),
    ],
    ids=["look-up", "call", "answer-not-taken-out", "fields-not-published"],
)
def test_the_fallback_is_told_the_stage_and_only_the_class_of_the_error(
    writer: Any,
    container: ModelONEXContainer,
    asked: list[Any],
    caplog: pytest.LogCaptureFixture,
    service: object,
    stage: str,
    error: str | None,
) -> None:
    if service is not None:
        _provide(container, service)
    assert _deliver(writer) == _NOTHING
    (failure,) = asked
    assert failure.stage.value == stage
    if error is not None:
        assert failure.error_type == error
    assert set(type(failure).model_fields) == {"stage", "error_type"}
    (warning,) = _warnings(caplog)
    assert failure.error_type in warning
    assert _PROMPT not in caplog.text


@pytest.mark.parametrize("stage", ["LOOK_UP", "CALL", "RESULT"])
def test_every_stage_attests_nothing_and_lets_the_class_be_logged(stage: str) -> None:
    failure = writer_module.ModelRequestNoopFailure(
        stage=writer_module.EnumRequestNoopStage[stage], error_type="KeyError"
    )
    answer = writer_module.unavailable_request_noop(failure)
    assert answer.fields == ModelRequestNoopFields(reason=None)
    assert answer.log_error_type is True


def test_the_logging_flag_decides_the_log_and_is_not_published(
    writer: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    real = writer_module.unavailable_request_noop

    def silent(failure: Any) -> Any:
        return real(failure).model_copy(update={"log_error_type": False})

    monkeypatch.setattr(writer_module, "unavailable_request_noop", silent)
    assert _deliver(writer) == _NOTHING
    assert _warnings(caplog) == []
    monkeypatch.setattr(writer_module, "unavailable_request_noop", real)
    assert _deliver(writer) == _NOTHING
    assert len(_warnings(caplog)) == 1


def test_the_stage_of_one_delivery_does_not_reach_the_next(
    writer: Any, container: ModelONEXContainer, asked: list[Any]
) -> None:
    _provide(container, _FieldsCannotBePublished())
    assert _deliver(writer) == _NOTHING
    assert _deliver(writer) == _NOTHING
    assert [failure.stage.value for failure in asked] == ["result", "result"]


def test_a_later_delivery_is_told_its_own_stage_not_the_one_before(
    writer: Any,
    container: ModelONEXContainer,
    asked: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stage kept on the writer and never reset would repeat the first one."""
    _provide(container, _FieldsCannotBePublished())
    assert _deliver(writer) == _NOTHING
    monkeypatch.setattr(container, "get_service", _cannot)
    assert _deliver(writer) == _NOTHING
    assert [failure.stage.value for failure in asked] == ["result", "look_up"]
