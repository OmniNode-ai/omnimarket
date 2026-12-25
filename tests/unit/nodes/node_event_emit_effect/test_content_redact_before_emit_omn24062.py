# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""content.captured is published whole, with no redaction step (OMN-27005).

Operator RULING 2026-12-06T22:19:23Z (amends 2026-12-04T18:43:06Z): team hook
capture stores the full payload of every hook event, and the operator never
decided to redact. OMN-24062 had routed ``content.captured`` through
``redact_capture``; this reverts it. The tests resolve the route the way the emit
path does -- through ``resolve_event_type`` and the transform the resolved target
names -- and prove, on every planted fixture from ``test_content_capture_omn19550.py``,
that the credential-shaped span reaches the published record unchanged, with no
marker, no ``redaction_state`` and no digest.

Each of these fails on a redacted or digest-only payload: the control at the
bottom applies ``redact_capture`` to the same record and shows the span replaced.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from omnimarket.nodes.node_emit_daemon.event_registry import (
    TOPIC_SCOPED_TRANSFORM_REGISTRY,
    TRANSFORM_REGISTRY,
)
from omnimarket.nodes.node_event_emit_effect.redaction import (
    plan_content_chunks,
    redact_capture,
)
from omnimarket.nodes.node_event_emit_effect.spool.topic_resolver import (
    resolve_event_type,
)
from tests.unit.nodes.node_event_emit_effect import (
    test_content_capture_omn19550 as capture_19550,
)

CONTENT_EVENT = "content.captured"


def _routed_transform() -> tuple[Callable[[dict[str, Any]], dict[str, Any]], str]:
    """The fan-out target's transform, as the daemon binds it."""
    (target,) = resolve_event_type(CONTENT_EVENT)
    assert target.transform_name == "passthrough"
    assert target.transform_name not in TOPIC_SCOPED_TRANSFORM_REGISTRY
    return TRANSFORM_REGISTRY[target.transform_name], target.topic


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(capture_19550.PLANTED))
def test_the_routed_transform_publishes_the_full_payload(name: str) -> None:
    before, secret, after = capture_19550.PLANTED[name]
    transform, _topic = _routed_transform()
    record = capture_19550._content_record(before + secret + after)
    published = transform(record)

    assert published["content"] == before + secret + after
    assert secret in published["content"]
    assert "[REDACTED:" not in json.dumps(published)
    assert "redaction_state" not in published
    assert not str(published["content"]).startswith("sha256:")


@pytest.mark.unit
def test_the_routed_transform_resolves_from_the_registry_entry() -> None:
    transform, topic = _routed_transform()
    assert topic == capture_19550.CONTENT_TOPIC
    assert transform(capture_19550._content_record("plain"))["content"] == "plain"


@pytest.mark.unit
def test_a_command_with_a_credential_crosses_unchanged() -> None:
    transform, _topic = _routed_transform()
    record = capture_19550._content_record("x")
    record["command"] = (
        'curl -H "Authorization: Bearer abc.def.ghi" https://example.test'
    )
    assert transform(record)["command"] == record["command"]


@pytest.mark.unit
def test_a_content_item_within_the_cap_crosses_uncut() -> None:
    content = "a" * 70_000
    plan = plan_content_chunks(content, capture_19550.CONTENT_TOPIC)
    assert "".join(plan.chunks) == content
    transform, _topic = _routed_transform()
    crossed = [
        transform(
            capture_19550._content_record(
                chunk, chunk_index=i, chunk_count=len(plan.chunks), truncated=False
            )
        )["content"]
        for i, chunk in enumerate(plan.chunks)
    ]
    assert "".join(crossed) == content


@pytest.mark.unit
def test_control_redact_capture_would_replace_the_planted_token() -> None:
    """The failing control: the redacting transform changes the same record, so
    the full-payload assertions above are ones a redacted route would fail."""
    before, secret, after = capture_19550.PLANTED["github_token"]
    record = capture_19550._content_record(before + secret + after)
    redacted = redact_capture(record, capture_19550.CONTENT_TOPIC)
    assert secret not in redacted["content"]
    assert redacted != record
