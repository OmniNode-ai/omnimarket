# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-24302: a hook event's full content reaches the stored row, whole.

RULING 2026-12-06T22:19:23Z: the full payload is captured; redaction was never
decided. Published and stored length must be equal for a body of any size, so
no stage between the hook record and the projection row may cut or redact.

Chain: hook content -> producer chunk plan -> the routed transform
(passthrough) -> the projection fold -> rows. The reassembled stored content
equals the published content byte for byte.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_emit_daemon.event_registry import TRANSFORM_REGISTRY
from omnimarket.nodes.node_event_emit_effect.redaction import (
    load_contract,
    plan_content_chunks,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    resolve_event_type,
)
from omnimarket.nodes.node_projection_session_content.handlers.session_content_fold import (
    fold_session_content,
)
from omnimarket.nodes.node_projection_session_content.models.model_session_content import (
    ModelSessionContentRecord,
)

PLANTED = "AKIA" + "IOSFODNN7EXAMPLE"
CONTENT_TOPIC = "onex.cmd.omniintelligence.content-captured.v1"


def _long_body(chars: int) -> str:
    unit = f"line with key {PLANTED} and filler text 0123456789\n"
    return (unit * (chars // len(unit) + 1))[:chars]


def _store(body: str) -> tuple[str, list[dict[str, object]]]:
    """Publish one synthetic body through the real stages; return stored text."""
    (target,) = resolve_event_type("content.captured")
    transform = TRANSFORM_REGISTRY[target.transform_name]
    plan = plan_content_chunks(body, target.topic)
    stored: list[str] = []
    published: list[dict[str, object]] = []
    for index, chunk in enumerate(plan.chunks):
        record = transform(
            {
                "session_id": "synthetic-session",
                "content_kind": "tool_response",
                "content": chunk,
                "chunk_index": index,
                "chunk_count": len(plan.chunks),
                "content_sha256": plan.content_sha256,
                "original_chars": plan.original_chars,
                "truncated": plan.truncated,
                "emitted_at": datetime(2026, 12, 13, tzinfo=UTC).isoformat(),
            }
        )
        published.append(record)
        row = fold_session_content(
            ModelSessionContentRecord.model_validate(record),
            source_topic=target.topic,
        )
        assert row.truncated is False
        assert row.redaction_state is None
        stored.append(row.content)
    return "".join(stored), published


@pytest.mark.unit
@pytest.mark.parametrize("chars", [70_000, 300_000])
def test_a_long_body_is_stored_at_its_published_length(chars: int) -> None:
    body = _long_body(chars)
    stored, published = _store(body)
    assert len(stored) == len(body) == chars
    assert stored == body
    assert PLANTED in stored
    assert all("redaction_state" not in p for p in published)
    assert hashlib.sha256(stored.encode()).hexdigest() == published[0]["content_sha256"]


@pytest.mark.unit
def test_a_body_beyond_the_old_two_mebichar_cap_is_not_cut() -> None:
    body = "x" * (2_097_152 + 5)
    plan = plan_content_chunks(body, CONTENT_TOPIC)
    assert plan.truncated is False
    assert "".join(plan.chunks) == body
    assert plan.original_chars == len(body)


@pytest.mark.unit
def test_the_contract_declares_no_cut_on_the_content_topic() -> None:
    policy = load_contract().topics[CONTENT_TOPIC].content_policy
    assert policy is not None
    assert policy.max_content_chars is None
