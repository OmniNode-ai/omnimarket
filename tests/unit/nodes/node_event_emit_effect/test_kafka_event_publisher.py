# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unit tests for ``KafkaEventPublisher`` (OMN-15987).

OMN-15987 finding 1: ``KafkaEventPublisher.publish()`` used to wrap its
async work in ``asyncio.run()``, which raises ``RuntimeError: asyncio.run()
cannot be called from a running event loop`` when ``handle()`` is invoked
from inside a running loop -- the shape canonical dispatch
(``RuntimeDispatch._invoke`` / ``NodeEffect._execute``) actually uses. The
failure was swallowed by ``_try_publish``'s broad ``except Exception`` into
``published=False``, indistinguishable from documented spool-only mode.
``KafkaEventPublisher`` had zero test coverage before this file.

These tests exercise the REAL ``KafkaEventPublisher`` class (real
threading/asyncio plumbing, real ``_publish_async``/``_publish_once``
control flow) with a fake in-process broker injected via the
``bus_factory`` seam -- no real Kafka connection, no mocks of
``KafkaEventPublisher`` itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
    KafkaEventPublisher,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolOutbox

pytestmark = pytest.mark.unit


class FakeAsyncBroker:
    """Minimal fake standing in for EventBusKafka's async lifecycle.

    Implements exactly the surface ``KafkaEventPublisher._publish_once``
    calls: ``start()``, ``publish(topic=, key=, value=, headers=)``,
    ``close()``. No network, no real Kafka client.
    """

    def __init__(self, *, fail: bool = False, hang_seconds: float = 0.0) -> None:
        self.started = False
        self.closed = False
        self.published: list[tuple[str, bytes | None, bytes, Any]] = []
        self._fail = fail
        self._hang_seconds = hang_seconds

    async def start(self) -> None:
        self.started = True

    async def publish(
        self, *, topic: str, key: bytes | None, value: bytes, headers: Any
    ) -> None:
        if self._hang_seconds:
            await asyncio.sleep(self._hang_seconds)
        if self._fail:
            raise RuntimeError("simulated broker failure")
        self.published.append((topic, key, value, headers))

    async def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# publish() from a plain sync context (no running loop) -- must still work.
# ---------------------------------------------------------------------------


def test_publish_from_sync_context_succeeds() -> None:
    broker = FakeAsyncBroker()
    publisher = KafkaEventPublisher("fake-bootstrap:9092", bus_factory=lambda: broker)

    publisher.publish(
        "onex.evt.omnimarket.event-emit-completed.v1",
        {"hello": "world"},
        key=None,
        correlation_id=None,
        timeout_seconds=2.0,
    )

    assert broker.started is True
    assert broker.closed is True
    assert len(broker.published) == 1
    topic, _key, value, headers = broker.published[0]
    assert topic == "onex.evt.omnimarket.event-emit-completed.v1"
    assert value == b'{"hello": "world"}'
    assert headers.correlation_id is not None


def test_publish_serializes_content_identity_in_typed_idempotency_key() -> None:
    broker = FakeAsyncBroker()
    publisher = KafkaEventPublisher("fake-bootstrap:9092", bus_factory=lambda: broker)
    content_event_id = (
        "038a80439a761a25394282d9a97dad9a6d8a86303d416f346c937f62773cb871"
    )

    publisher.publish(
        "onex.evt.omniclaude.tool-executed.v1",
        {"redaction_state": "redacted"},
        key=None,
        correlation_id=None,
        content_event_id=content_event_id,
        timeout_seconds=2.0,
    )

    assert len(broker.published) == 1
    _topic, _key, _value, headers = broker.published[0]
    assert headers.idempotency_key == content_event_id


# ---------------------------------------------------------------------------
# publish() from INSIDE a running event loop -- the exact shape canonical
# dispatch uses, and the exact case that raised RuntimeError before the fix.
# ---------------------------------------------------------------------------


async def test_publish_from_inside_running_loop_succeeds() -> None:
    """This test function is itself a coroutine driven by a running event
    loop (asyncio_mode = auto). Calling the *synchronous*
    ``KafkaEventPublisher.publish()`` from here reproduces exactly the
    canonical-dispatch shape (RuntimeDispatch._invoke calls a sync def-B
    handler's handle() synchronously from inside its own running loop).

    Before the fix: ``asyncio.run()`` inside ``publish()`` raised
    ``RuntimeError: asyncio.run() cannot be called from a running event
    loop``. After the fix: the background dedicated-thread loop makes the
    calling thread's loop state irrelevant.
    """
    broker = FakeAsyncBroker()
    publisher = KafkaEventPublisher("fake-bootstrap:9092", bus_factory=lambda: broker)

    # No RuntimeError -- this is the regression assertion.
    publisher.publish(
        "onex.evt.omnimarket.event-emit-completed.v1",
        {"in_loop": True},
        key="partition-key",
        correlation_id="11111111-1111-1111-1111-111111111111",
        timeout_seconds=2.0,
    )

    assert broker.started is True
    assert broker.closed is True
    assert len(broker.published) == 1
    topic, key, _value, headers = broker.published[0]
    assert topic == "onex.evt.omnimarket.event-emit-completed.v1"
    assert key == b"partition-key"
    assert str(headers.correlation_id) == "11111111-1111-1111-1111-111111111111"


async def test_handler_handle_from_inside_running_loop_publishes(
    tmp_path: Path,
) -> None:
    """End-to-end: HandlerEventEmitEffect.handle() -- the sync def-B handler
    canonical dispatch calls from inside a running loop -- wired to the
    REAL KafkaEventPublisher (fake broker injected), driven from inside a
    running event loop. Asserts published=True and no RuntimeError,
    matching OMN-15987's required regression coverage exactly.
    """
    broker = FakeAsyncBroker()
    publisher = KafkaEventPublisher("fake-bootstrap:9092", bus_factory=lambda: broker)
    spool = SpoolOutbox(tmp_path / "spool")
    handler = HandlerEventEmitEffect(spool=spool, publish_adapter=publisher)

    request = ModelEmitRequest(
        event_type="session.started", payload={"session_id": "in-loop"}
    )
    result = handler.handle(request)

    assert result.published is True
    assert result.spool_only is False
    assert result.topics_published == ["onex.evt.omniclaude.session-started.v1"]
    assert len(broker.published) == 1
    assert spool.pending_count() == 0


def test_capture_handler_serializes_post_redaction_identity_on_first_publish(
    tmp_path: Path,
) -> None:
    """The first broker record carries a typed key without wrapping payload."""
    broker = FakeAsyncBroker()
    publisher = KafkaEventPublisher("fake-bootstrap:9092", bus_factory=lambda: broker)
    handler = HandlerEventEmitEffect(
        spool=SpoolOutbox(tmp_path / "spool"), publish_adapter=publisher
    )

    result = handler.handle(
        ModelEmitRequest(
            event_type="skill.started",
            payload={
                "run_id": "header-run",
                "skill_name": "x",
                "correlation_id": "c-1",
                "details": {"b": "\u03b1", "a": [1, True]},
            },
        )
    )

    assert result.published is True
    topic, _key, value, headers = broker.published[0]
    published_payload = json.loads(value)
    assert isinstance(published_payload["details"], str)
    assert published_payload["details"].startswith("sha256:")
    expected = hashlib.sha256(
        (
            topic
            + "\n"
            + json.dumps(
                published_payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                default=str,
            )
        ).encode("utf-8")
    ).hexdigest()
    assert headers.idempotency_key == expected


async def test_publish_broker_failure_inside_running_loop_propagates_as_failure() -> (
    None
):
    """A genuine broker failure (not the asyncio.run() wiring bug) must
    still surface as a normal publish failure -- proving the fix didn't
    turn broker errors into silent successes."""
    broker = FakeAsyncBroker(fail=True)
    publisher = KafkaEventPublisher("fake-bootstrap:9092", bus_factory=lambda: broker)

    with pytest.raises(RuntimeError, match="simulated broker failure"):
        publisher.publish(
            "onex.evt.omnimarket.event-emit-completed.v1",
            {},
            key=None,
            correlation_id=None,
            timeout_seconds=2.0,
        )
    assert broker.closed is True  # finally block still closes the bus


async def test_publish_timeout_inside_running_loop_raises_timeout() -> None:
    """A hung broker call is bounded by timeout_seconds, not left to hang
    forever -- exercised from inside a running loop."""
    broker = FakeAsyncBroker(hang_seconds=5.0)
    publisher = KafkaEventPublisher("fake-bootstrap:9092", bus_factory=lambda: broker)

    with pytest.raises((TimeoutError, asyncio.TimeoutError)):
        publisher.publish(
            "onex.evt.omnimarket.event-emit-completed.v1",
            {},
            key=None,
            correlation_id=None,
            timeout_seconds=0.2,
        )


# ---------------------------------------------------------------------------
# _build_default_bus() -- the REAL default factory (OMN-16049).
#
# Every test above injects ``bus_factory``, so the default factory itself had
# zero coverage. It seeded ``ModelKafkaEventBusConfig.environment`` from
# ``OMNICLAUDE_PUBLISHER_ENVIRONMENT`` defaulted to "", which the config model
# rejects ("environment cannot be empty") -- so on any deployment that does not
# set that omniclaude-namespaced variable (onex-dev does not), EVERY real
# publish raised and was swallowed by ``_try_publish`` into ``published=False``.
# ---------------------------------------------------------------------------


def test_build_default_bus_succeeds_when_publisher_environment_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default bus factory must not depend on OMNICLAUDE_PUBLISHER_ENVIRONMENT.

    RED before the fix: raises ProtocolConfigurationError
    "environment cannot be empty" because the handler passed "" explicitly,
    overriding the config model's own valid ``default="local"``.
    """
    monkeypatch.delenv("OMNICLAUDE_PUBLISHER_ENVIRONMENT", raising=False)
    monkeypatch.delenv("KAFKA_ENVIRONMENT", raising=False)

    publisher = KafkaEventPublisher("fake-bootstrap:9092")

    bus = publisher._build_default_bus()

    assert bus is not None


def test_build_default_bus_uses_standard_kafka_environment_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KAFKA_ENVIRONMENT -- the runtime's standard source, applied by
    ``apply_environment_overrides()`` -- must drive the bus environment."""
    monkeypatch.delenv("OMNICLAUDE_PUBLISHER_ENVIRONMENT", raising=False)
    monkeypatch.setenv("KAFKA_ENVIRONMENT", "onex-dev")

    publisher = KafkaEventPublisher("fake-bootstrap:9092")

    bus = publisher._build_default_bus()

    assert bus._environment == "onex-dev"
