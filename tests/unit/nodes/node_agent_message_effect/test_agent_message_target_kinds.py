# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Failure-first: retract and upvote reference a target message id, and the signature covers it."""

from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from omnimarket.enums.enum_agent_message_kind import EnumAgentMessageKind
from omnimarket.handlers.agent_message.signature import (
    sign_message,
    verify_signature,
)
from omnimarket.models.agent_message.model_agent_message import ModelAgentMessage
from omnimarket.models.agent_message.model_agent_signing_key import (
    ModelAgentSigningKey,
)
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    decode_message,
)

pytestmark = pytest.mark.unit

_BASE = {
    "from": "alice",
    "to": "all",
    "thread": "t-1",
    "text": "retract",
    "sent_at": "2026-12-14T17:00:00+00:00",
    "platform": "claude",
    "message_id": "m-2",
    "message_schema_version": 1,
}


def test_the_two_new_kinds_exist() -> None:
    assert {k.value for k in EnumAgentMessageKind} >= {"retract", "upvote"}


@pytest.mark.parametrize("kind", ["retract", "upvote"])
def test_a_reference_kind_needs_a_target(kind: str) -> None:
    with pytest.raises(ValidationError):
        ModelAgentMessage.model_validate({**_BASE, "kind": kind})
    ok = ModelAgentMessage.model_validate(
        {**_BASE, "kind": kind, "target_message_id": "m-1"}
    )
    assert ok.target_message_id == "m-1"


def test_a_plain_kind_takes_no_target() -> None:
    with pytest.raises(ValidationError):
        ModelAgentMessage.model_validate(
            {**_BASE, "kind": "message", "target_message_id": "m-1"}
        )


def test_the_target_is_covered_by_the_signature() -> None:
    seed = Ed25519PrivateKey.generate()
    raw = seed.private_bytes_raw()
    key = ModelAgentSigningKey(key_id="k1", seed=base64.b64encode(raw).decode())
    public = base64.b64encode(seed.public_key().public_bytes_raw()).decode()
    message = ModelAgentMessage.model_validate(
        {**_BASE, "kind": "upvote", "target_message_id": "m-1"}
    )
    proof = sign_message(message, key)
    assert verify_signature(message, proof, public)
    moved = message.model_copy(update={"target_message_id": "m-9"})
    assert not verify_signature(moved, proof, public)


def test_the_target_survives_the_wire() -> None:
    import json

    message = ModelAgentMessage.model_validate(
        {**_BASE, "kind": "retract", "target_message_id": "m-1"}
    )
    wire = json.dumps(message.model_dump(mode="json", by_alias=True, exclude_none=True))
    assert decode_message(wire.encode()).target_message_id == "m-1"
