# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26905: a harness attempt record publish resolves a posture and is delivered.

The harness cost publisher emits ``delegation.harness.attempt.recorded`` on the topic the
llm delegation contract declares. The event registry named neither, so
``node_event_emit_effect`` refused the publish (fail closed) once the id was a valid UUID.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.models.model_harness_backend_call import ModelHarnessAttemptRecord
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    JsonType,
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolOutbox
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    resolve_override_transform,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    harness_attempt_event_id,
)

pytestmark = pytest.mark.unit

_TOPIC = "onex.evt.omnimarket.delegation-harness-attempt-recorded.v1"
_EVENT_TYPE = "delegation.harness.attempt.recorded"


class _FakePublishAdapter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, JsonType, str | None]] = []

    def publish(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.calls.append((topic, payload, key))


def _request() -> ModelEmitRequest:
    request_id = uuid4()
    record = ModelHarnessAttemptRecord(
        request_id=request_id,
        attempt=1,
        tier="t",
        backend_id="b",
        harness="claude-glm",
        wall_seconds=1.0,
        cost_usd=Decimal("0"),
        exit_cause="ok",
        accepted=True,
    )
    return ModelEmitRequest(
        event_type=_EVENT_TYPE,
        payload=record.model_dump(mode="json"),
        topic=_TOPIC,
        event_id=harness_attempt_event_id(request_id, 1),
        correlation_id=str(request_id),
        partition_key=str(request_id),
    )


def test_attempt_posture_resolves_for_the_override() -> None:
    # Declared, needs no transform: ids, enums, counts and a gate reason, no prompt or answer.
    assert resolve_override_transform(_TOPIC, _EVENT_TYPE) is None


def test_attempt_record_is_delivered(tmp_path: Path) -> None:
    adapter = _FakePublishAdapter()
    spool = SpoolOutbox(tmp_path / "spool")
    HandlerEventEmitEffect(spool=spool, publish_adapter=adapter).handle(_request())
    assert [t for t, _, _ in adapter.calls] == [_TOPIC]
    assert spool.pending_count() == 0
