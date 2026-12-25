# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The harness attempt record is emitted with an id the emit effect accepts (OMN-26905).

The producer built ``<request_id>:<attempt>``; the emit request's id pattern refuses a
colon, so every attempt event was rejected. The id is now a UUID derived from the
request id and the attempt number: valid, and stable across replays of one attempt.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from omnimarket.events.emit_effect_topic_publisher import EmitEffectTopicPublisher
from omnimarket.nodes.node_event_emit_effect import ModelEmitRequest
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    HandlerHarnessCostPublisher,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
)

_REAL_PUBLISH = EmitEffectTopicPublisher.publish
_TOPIC = "onex.evt.omnimarket.delegation-harness-attempt-recorded.v1"


def _attempt(request_id: UUID, n: int) -> ModelHarnessAttemptRecord:
    return ModelHarnessAttemptRecord(
        request_id=request_id,
        attempt=n,
        tier="t",
        backend_id="b",
        harness="claude-glm",
        wall_seconds=1.0,
        cost_usd=Decimal("0"),
        exit_cause="ok",
        accepted=n > 1,
    )


class _Capture:
    def __init__(self) -> None:
        self.requests: list[ModelEmitRequest] = []

    def handle(self, request: ModelEmitRequest) -> None:
        self.requests.append(request)


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> _Capture:
    cap = _Capture()
    import omnimarket.nodes.node_event_emit_effect as emit

    # tests/conftest.py stubs publish for every test; this one needs the real path so
    # the id reaches the emit request's own validation.
    monkeypatch.setattr(EmitEffectTopicPublisher, "publish", _REAL_PUBLISH)
    monkeypatch.setattr(emit, "HandlerEventEmitEffect", lambda: cap)
    return cap


def test_first_and_second_attempt_are_accepted_by_the_emit_request(
    capture: _Capture,
) -> None:
    request_id = uuid4()
    recorder = HandlerHarnessCostPublisher(_TOPIC)
    recorder.record(_attempt(request_id, 1))
    recorder.record(_attempt(request_id, 2))
    # A rejected id never reaches the handler: the publisher swallows the validation error.
    assert len(capture.requests) == 2
    ids = [r.event_id for r in capture.requests]
    assert len(set(ids)) == 2
    for event_id in ids:
        ModelEmitRequest.model_validate(
            {"event_type": "x", "topic": _TOPIC, "payload": {}, "event_id": event_id}
        )
        assert ":" not in event_id


def test_event_id_is_stable_for_one_attempt(capture: _Capture) -> None:
    request_id = uuid4()
    recorder = HandlerHarnessCostPublisher(_TOPIC)
    recorder.record(_attempt(request_id, 2))
    recorder.record(_attempt(request_id, 2))
    a: Any = capture.requests
    assert a[0].event_id == a[1].event_id
