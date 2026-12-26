# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent message projection is a reader: it refuses a spoofed or unknown sender with the typed reason."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_agent_message_verification_reason import (
    EnumAgentMessageVerificationReason as Reason,
)
from omnimarket.handlers.agent_message.signature import sign_message
from omnimarket.models.agent_message.model_agent_message import ModelAgentMessage
from omnimarket.nodes.node_projection_agent_message.models import (
    EnumAgentMessageRefusalReason,
    EnumAgentMessageRowStatus,
    ModelAgentMessageDelivery,
    ModelAgentMessageRow,
)
from omnimarket.nodes.node_projection_agent_message.projector_agent_message import (
    AgentMessageProjector,
)
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
    TestAgent,
    make_agent,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.agent-message.v1"
ALICE = make_agent("claude-a", "dev-login-a")
MALLORY = make_agent("codex-b", "dev-login-b")


def _directory(*, legacy_allowed: bool = True) -> FakeAgentDirectory:
    return FakeAgentDirectory(
        registered={a.name: a.registered() for a in (ALICE, MALLORY)},
        legacy_allowed=legacy_allowed,
    )


def _fields(**over: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "from": "claude-a",
        "to": "codex-b",
        "thread": "proof",
        "kind": "message",
        "text": "synthetic proof message",
        "sent_at": datetime(2026, 11, 24, 22, 17, tzinfo=UTC).isoformat(),
        "platform": "claude",
        "message_id": "m-1",
        "message_schema_version": 1,
    }
    base.update(over)
    return base


def _signed(signer: TestAgent, **over: object) -> dict[str, Any]:
    message = ModelAgentMessage.model_validate(_fields(**over))
    proof = sign_message(message, signer.signing_key())
    signed = message.model_copy(update={"sender_proof": proof})
    return signed.model_dump(mode="json", by_alias=True, exclude_none=True)


def _read(
    payload: dict[str, Any], directory: FakeAgentDirectory
) -> ModelAgentMessageRow:
    delivery = ModelAgentMessageDelivery(
        topic=TOPIC, partition=0, offset=0, payload={"payload": payload}
    )
    return asyncio.run(AgentMessageProjector().read(delivery, directory))


def _assert_refused(row: ModelAgentMessageRow, reason: Reason) -> None:
    assert row.status is EnumAgentMessageRowStatus.REFUSED
    assert row.refusal_reason is EnumAgentMessageRefusalReason.REFUSED
    assert row.verification_reason is reason
    assert row.refusal_detail is not None
    assert row.refusal_detail.startswith(f"{reason.value}: ")
    assert row.from_agent is None
    assert row.sender_verified is False


def test_the_registered_sender_is_an_ok_verified_row() -> None:
    row = _read(_signed(ALICE), _directory())
    assert row.status is EnumAgentMessageRowStatus.OK
    assert (row.from_agent, row.sender_verified) == ("claude-a", True)


def test_a_spoofed_sender_is_refused_with_sender_mismatch() -> None:
    _assert_refused(_read(_signed(MALLORY), _directory()), Reason.SENDER_MISMATCH)


def test_an_edited_body_is_refused_with_sender_mismatch() -> None:
    payload = {**_signed(ALICE), "text": "edited after signing"}
    _assert_refused(_read(payload, _directory()), Reason.SENDER_MISMATCH)


def test_an_unknown_sender_is_refused() -> None:
    stranger = make_agent("stranger", "dev-login-c")
    row = _read(_signed(stranger, **{"from": "stranger"}), _directory())
    _assert_refused(row, Reason.UNKNOWN_SENDER)


def test_a_legacy_message_is_read_unverified_until_the_cutover() -> None:
    legacy = _fields()
    del legacy["message_id"], legacy["message_schema_version"]
    row = _read(legacy, _directory())
    assert row.status is EnumAgentMessageRowStatus.OK
    assert row.sender_verified is False
    _assert_refused(
        _read(legacy, _directory(legacy_allowed=False)), Reason.MISSING_PROOF
    )


def test_a_signed_retract_keeps_its_kind_and_is_verified() -> None:
    payload = _signed(ALICE, kind="retract", target_message_id="m-0", text="m-0")
    row = _read(payload, _directory())
    assert (row.status, row.kind, row.sender_verified) == (
        EnumAgentMessageRowStatus.OK,
        "retract",
        True,
    )


def test_a_signed_record_missing_a_typed_field_is_refused() -> None:
    payload = _signed(ALICE)
    del payload["thread"]
    row = _read(payload, _directory())
    assert row.status is EnumAgentMessageRowStatus.REFUSED
    assert row.verification_reason is Reason.MALFORMED_MESSAGE


def test_an_oversize_body_is_refused_with_its_own_reason() -> None:
    row = _read(_fields(text="x" * 8001), _directory())
    assert row.status is EnumAgentMessageRowStatus.REFUSED
    assert row.verification_reason is Reason.OVERSIZE_BODY


def test_the_dead_letter_copy_names_the_typed_reason() -> None:
    projector = AgentMessageProjector(dlq_topics=["dlq"])
    delivery = ModelAgentMessageDelivery(
        topic=TOPIC, partition=0, offset=3, payload=_signed(MALLORY)
    )
    row = asyncio.run(projector.read(delivery, _directory()))
    envelope = projector.dlq_envelope(delivery, row)
    assert envelope is not None
    assert json.loads(envelope[1])["verification_reason"] == "sender_mismatch"


def test_the_projection_reads_the_same_registry_folders_as_the_node() -> None:
    def contract(node: str) -> dict[str, Any]:
        text = resources.files(f"omnimarket.nodes.{node}").joinpath("contract.yaml")
        loaded: dict[str, Any] = yaml.safe_load(text.read_text())
        return loaded

    projection = contract("node_projection_agent_message")["sender_proof"]
    node = contract("node_agent_message_effect")["message_contract"]
    assert projection["deployed"] is True
    assert projection["settings_store"] == node["settings_store"]
