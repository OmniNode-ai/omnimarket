# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The code_ref_pin form: the signed command the dev deploy agent's pin handler accepts (OMN-19998).

The deploy agent verifies the envelope's HMAC (``deploy_agent.auth.verify_command``) before it reads ``command``, then
applies a ``code_ref_pin`` command with ``ModelDevLaneCodeRefPinCommand``: dev lane only, ``set`` needs branch, head, pr,
ticket and a time limit of at most 240 minutes, ``release`` names none of them, and no other key is accepted. The agent's
check is mirrored below from its own source (named in ``agent_wire.json``). Known good: the envelope the handler publishes
verifies and the pin model accepts it. Known bad: an unsigned envelope, a tampered one, a wrong key and a wrong lane are
each refused, the last before anything is signed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from omnimarket.models.branch_deploy_command import (
    ModelBranchDeployCommandRequest,
)
from omnimarket.nodes.node_branch_deploy_command_effect.handlers.handler_branch_deploy_command import (
    HandlerBranchDeployCommand,
    load_command_topic,
)
from tests.nodes.node_branch_deploy_command_effect.support import (
    SIGNING_ENV,
    SIGNING_KEY,
    FakeBus,
    overlay,
)

pytestmark = pytest.mark.unit

WIRE = json.loads((Path(__file__).resolve().parent / "agent_wire.json").read_text())
HEAD = "b" * 40
CORRELATION_ID = UUID("00000000-0000-0000-0000-0000000000a1")


@pytest.fixture(autouse=True)
def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SIGNING_ENV, SIGNING_KEY)


def agent_verify_command(envelope: dict[str, Any], secret: str) -> bool:
    """deploy_agent.auth.verify_command, mirrored: HMAC-SHA256 over sorted compact JSON minus ``_signature``."""
    signature = envelope.get("_signature")
    if not secret or not signature:
        return False
    body = {k: v for k, v in envelope.items() if k != "_signature"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


def agent_accepts_pin(envelope: dict[str, Any]) -> bool:
    """ModelDevLaneCodeRefPinCommand's rules, mirrored: known keys only, dev only, set complete, ttl bounded."""
    if not set(envelope) <= set(WIRE["code_ref_pin_fields"]):
        return False
    if (
        envelope.get("command") != "code_ref_pin"
        or envelope.get("runtime_lane") != "dev"
    ):
        return False
    if envelope.get("action") not in ("set", "release"):
        return False
    if not 0 <= envelope.get("ttl_minutes", 0) <= WIRE["code_ref_pin_max_ttl_minutes"]:
        return False
    if envelope["action"] == "set":
        return bool(
            envelope.get("branch")
            and envelope.get("head")
            and envelope.get("pr", 0) > 0
            and envelope.get("ticket")
            and envelope.get("ttl_minutes", 0) > 0
        )
    return True


def pin_request(**cells: Any) -> ModelBranchDeployCommandRequest:
    base: dict[str, Any] = {
        "correlation_id": CORRELATION_ID,
        "mode": "deploy",
        "form": "code_ref_pin",
        "runtime_lane": "dev",
        "requested_by": "lane-a",
        "action": "set",
        "branch": "omn-26000-fix",
        "head": HEAD,
        "pr": 6453,
        "ticket": "OMN-26000",
        "ttl_minutes": 60,
    }
    base.update(cells)
    return ModelBranchDeployCommandRequest(**base)


async def published(req: ModelBranchDeployCommandRequest) -> tuple[Any, FakeBus]:
    bus = FakeBus()
    result = await HandlerBranchDeployCommand(event_bus=bus, overlay=overlay()).handle(
        req
    )
    return result, bus


async def test_set_envelope_verifies_and_the_agent_accepts_it() -> None:
    result, bus = await published(pin_request())
    assert result.status == "published"
    topic, _key, value = bus.published[0]
    assert topic == load_command_topic()
    envelope = json.loads(value)
    assert agent_verify_command(envelope, SIGNING_KEY)
    assert agent_accepts_pin(envelope)
    assert envelope["command"] == "code_ref_pin"
    assert envelope["head"] == HEAD
    assert "open_pr" not in envelope
    assert "scope" not in envelope


async def test_release_envelope_verifies_and_names_no_pin_cells() -> None:
    result, bus = await published(
        pin_request(
            action="release", branch="", head="", pr=0, ticket="", ttl_minutes=0
        )
    )
    assert result.status == "published"
    envelope = json.loads(bus.published[0][2])
    assert agent_verify_command(envelope, SIGNING_KEY)
    assert agent_accepts_pin(envelope)
    assert "branch" not in envelope
    assert "ttl_minutes" not in envelope


async def test_envelope_signed_with_another_key_does_not_verify() -> None:
    _result, bus = await published(pin_request())
    envelope = json.loads(bus.published[0][2])
    assert not agent_verify_command(envelope, "another-key")


async def test_unsigned_and_tampered_envelopes_are_refused() -> None:
    _result, bus = await published(pin_request())
    envelope = json.loads(bus.published[0][2])
    unsigned = {k: v for k, v in envelope.items() if k != "_signature"}
    assert not agent_verify_command(unsigned, SIGNING_KEY)
    assert not agent_verify_command({**envelope, "head": "c" * 40}, SIGNING_KEY)


async def test_missing_signing_key_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(SIGNING_ENV)
    result, bus = await published(pin_request())
    assert result.status == "refused"
    assert bus.published == []


@pytest.mark.parametrize(
    "cells",
    [
        {"runtime_lane": "lane-a"},
        {"ttl_minutes": 241},
        {"ttl_minutes": 0},
        {"ticket": ""},
        {"head": ""},
        {"pr": 0},
        {"action": None},
        {"mode": "rollback"},
        {"git_ref": HEAD},
    ],
)
def test_malformed_pin_requests_are_refused_before_signing(
    cells: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        pin_request(**cells)


def test_release_with_pin_cells_is_refused() -> None:
    with pytest.raises(ValidationError):
        pin_request(action="release")


def test_pr_form_refuses_the_pin_cells() -> None:
    with pytest.raises(ValidationError):
        ModelBranchDeployCommandRequest(
            correlation_id=CORRELATION_ID,
            mode="deploy",
            runtime_lane="dev",
            repo="omnibase_infra",
            pr_number=1,
            git_ref=HEAD,
            rollback_actor="a",
            rollback_reason="r",
            requested_by="u",
            ticket="OMN-1",
        )


def test_pr_form_still_needs_its_rebuild_cells() -> None:
    with pytest.raises(ValidationError):
        ModelBranchDeployCommandRequest(
            correlation_id=CORRELATION_ID,
            mode="deploy",
            runtime_lane="dev",
            pr_number=1,
            requested_by="u",
        )
