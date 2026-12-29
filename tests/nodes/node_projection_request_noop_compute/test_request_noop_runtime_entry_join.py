# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28681 AC1 AC2: the writer publishes generated fields, also when the decision fails.

``unavailable_request_noop`` stands in the writer's own handler file and the
writer calls it by that name. Only the database connection is a stand-in.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.delegation.wire.model_delegation_wire_request import (
    ModelDelegationRequest,
)

from omnimarket.enums.enum_projection_noop_reason import EnumProjectionNoopReason
from omnimarket.models.model_projection_request_noop import (
    ModelRequestNoopAnswer,
    ModelRequestNoopFailure,
    ModelRequestNoopFields,
)
from omnimarket.nodes.node_projection_delegation.handlers import (
    handler_runtime_writer as writer_module,
)
from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    CLOUD_RUN_PROMPTS,
)
from omnimarket.projection.runner import BaseProjectionRunner

pytestmark = pytest.mark.unit

_REQUEST_TOPIC = "onex.cmd.omnibase-infra.delegation-request.v1"
_TENANT = "00000000-0000-4000-8000-000000028681"


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A writer whose container has no decision service."""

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
    built = writer_module.DelegationProjectionWriter(
        ModelONEXContainer(enable_service_registry=True)
    )
    yield built
    built.close()
    CLOUD_RUN_PROMPTS.clear()


def _request() -> dict[str, Any]:
    command = ModelDelegationRequest(
        prompt="Summarise the report in three bullets.",
        task_type="document",
        correlation_id=uuid4(),
        tenant_id=_TENANT,
        emitted_at=datetime.now(UTC),
    ).model_dump(mode="json", exclude_none=True)
    return command | {"_topic": _REQUEST_TOPIC, "_partition": 0, "_offset": 1}


def test_without_a_decision_service_no_key_is_added(writer: Any) -> None:
    assert writer.handle(_request()) == {"projected": False}


def test_the_writer_publishes_what_the_fallback_answers(
    writer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fallback(failure: ModelRequestNoopFailure) -> ModelRequestNoopAnswer:
        return ModelRequestNoopAnswer(
            fields=ModelRequestNoopFields(reason=EnumProjectionNoopReason.SKIPPED),
            log_error_type=True,
        )

    monkeypatch.setattr(writer_module, "unavailable_request_noop", fallback)
    assert writer.handle(_request()) == {
        "projected": False,
        "projection_noop_reason": "skipped",
    }


def test_two_records_in_one_delivery_are_refused(
    writer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cls = writer_module.HandlerCloudRunPrompt
    real = cls.project_event

    async def twice(runner: Any, topic: str, data: Any, meta: Any) -> bool:
        await real(runner, topic, data, meta)
        return await real(runner, topic, data, meta)

    monkeypatch.setattr(cls, "project_event", twice)
    with pytest.raises(ValueError, match="too many values"):
        writer.handle(_request())
