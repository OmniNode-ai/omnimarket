# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The emit drain reads the one shared Kafka permanent verdict (OMN-19092).

``omnibase_infra`` declares which Kafka failures retrying cannot fix. This node
acts on one of those kinds, a topic authorization refusal, and keeps every other
failure spooled for retry. The classifier answers *what* a failure is; what the
drain does with the answer stays here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from aiokafka.errors import (
    AuthenticationFailedError,
    KafkaConnectionError,
    KafkaTimeoutError,
    NotLeaderForPartitionError,
    TopicAuthorizationFailedError,
)
from omnibase_infra.enums.enum_kafka_permanent_failure import (
    EnumKafkaPermanentFailure,
)
from omnibase_infra.handlers.kafka_permanent_failure import (
    classify_permanent_kafka_failure,
)

from omnimarket.nodes.node_event_emit_effect.handlers import (
    handler_event_emit_effect as module,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    JsonType,
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.spool.spool_outbox import SpoolOutbox

pytestmark = pytest.mark.unit

_TOPIC = "onex.evt.omniclaude.omn19092-probe.v1"


class _RaisingAdapter:
    """Raises ``failure`` on every publish until it is cleared."""

    def __init__(self, failure: Exception | None) -> None:
        self.failure = failure
        self.published: list[str] = []

    def publish(
        self,
        topic: str,
        payload: JsonType,
        *,
        key: str | None,
        correlation_id: str | None,
        content_event_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        if self.failure is not None:
            raise self.failure
        self.published.append(topic)


def _wrapped(cause: Exception) -> Exception:
    error = RuntimeError("publish failed")
    error.__cause__ = cause
    return error


def _emit(spool: SpoolOutbox, adapter: _RaisingAdapter) -> None:
    module.HandlerEventEmitEffect(spool=spool, publish_adapter=adapter).handle(
        ModelEmitRequest(
            event_type="team.evidence.written",
            topic=_TOPIC,
            payload={"session_id": "s", "task_id": "t"},
        )
    )


def test_ac1_node_keeps_no_definition_of_its_own() -> None:
    """Falsifier: a caller still keeps a private list beside the shared one."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert "TopicAuthorizationFailedError" not in imported
    assert "classify_permanent_kafka_failure" in imported
    assert not hasattr(module, "_is_topic_authorization_refusal")


def test_ac1_the_drain_asks_the_shared_classifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        module,
        "classify_permanent_kafka_failure",
        lambda _exc: EnumKafkaPermanentFailure.TOPIC_AUTHORIZATION_REFUSED,
    )
    spool = SpoolOutbox(tmp_path / "spool")
    _emit(spool, _RaisingAdapter(RuntimeError("unrecognised by the node")))
    assert spool.quarantined_count() == 1


def test_ac1_shared_answer_names_both_questions() -> None:
    assert (
        classify_permanent_kafka_failure(AuthenticationFailedError())
        is EnumKafkaPermanentFailure.CONNECT_AUTHENTICATION_REJECTED
    )
    assert (
        classify_permanent_kafka_failure(TopicAuthorizationFailedError(_TOPIC))
        is EnumKafkaPermanentFailure.TOPIC_AUTHORIZATION_REFUSED
    )


def test_ac2_wrapped_refusal_is_quarantined_by_type(tmp_path: Path) -> None:
    spool = SpoolOutbox(tmp_path / "spool")
    _emit(spool, _RaisingAdapter(_wrapped(TopicAuthorizationFailedError(_TOPIC))))
    assert spool.quarantined_count() == 1
    assert spool.pending_count() == 0


def test_ac2_a_message_naming_the_error_is_not_a_verdict(tmp_path: Path) -> None:
    spool = SpoolOutbox(tmp_path / "spool")
    lookalike = RuntimeError("TopicAuthorizationFailedError: not authorized")
    _emit(spool, _RaisingAdapter(lookalike))
    assert spool.quarantined_count() == 0
    assert spool.pending_count() == 1


@pytest.mark.parametrize(
    "failure",
    [
        KafkaConnectionError("refused"),
        KafkaTimeoutError(),
        NotLeaderForPartitionError(),
        TimeoutError(),
        # A connect verdict is not the publish drain's to act on.
        AuthenticationFailedError(),
    ],
    ids=lambda failure: type(failure).__name__,
)
def test_ac3_ac4_other_failures_stay_spooled_and_go_out_later(
    tmp_path: Path, failure: Exception
) -> None:
    spool = SpoolOutbox(tmp_path / "spool")
    adapter = _RaisingAdapter(_wrapped(failure))
    _emit(spool, adapter)
    assert spool.quarantined_count() == 0
    assert spool.pending_count() == 1

    adapter.failure = None
    _emit(spool, adapter)
    assert spool.pending_count() == 0
    assert adapter.published == [_TOPIC, _TOPIC]


def test_ac5_the_shared_definition_sits_below_this_consumer() -> None:
    assert classify_permanent_kafka_failure.__module__.startswith("omnibase_infra.")
    source = Path(
        __import__(classify_permanent_kafka_failure.__module__, fromlist=["_"]).__file__
    ).read_text(encoding="utf-8")
    assert "import omnimarket" not in source
    assert "from omnimarket" not in source
