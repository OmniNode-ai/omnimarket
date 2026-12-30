# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The branch deploy carries a dev member host key to the deploy agent (OMN-27498).

The hook-event projection stayed stale after its writer fix merged because the one consumer holding its single
partition is a dev runtime member on another host, and the branch deploy only ever rebuilt the main dev runtime: the
member kept the image built before the fix. The deploy agent already redeploys a named member when its rebuild
command carries ``member`` (OMN-27397). These tests pin the seam: the envelope carries the member key when set and
omits it when empty (byte-identical to before), the key stays within the agent's wire contract, a member is a dev
lane concept only, and the full orchestrator chain threads the key through the real command effect.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.branch_deploy_command import ModelBranchDeployCommandRequest
from omnimarket.nodes.node_branch_deploy_command_effect.handlers.handler_branch_deploy_command import (
    HandlerBranchDeployCommand,
)
from tests.nodes.node_branch_deploy_command_effect.support import (
    SIGNING_ENV,
    SIGNING_KEY,
    FakeBus,
    overlay,
    request,
)
from tests.nodes.node_branch_deploy_orchestrator.support import (
    FLOWS,
    Plant,
)
from tests.nodes.node_branch_deploy_orchestrator.support import (
    request as orch_request,
)

pytestmark = pytest.mark.unit

WIRE_FILE = Path(__file__).resolve().parent / "agent_wire.json"


@pytest.fixture(autouse=True)
def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SIGNING_ENV, SIGNING_KEY)


async def _published_envelope(**cells: Any) -> dict[str, Any]:
    bus = FakeBus()
    handler = HandlerBranchDeployCommand(event_bus=bus, overlay=overlay())
    await handler.handle(request(**cells))
    return json.loads(bus.published[0][2])


async def test_golden_member_envelope() -> None:
    """A command naming a member publishes the key, within the agent's wire contract."""
    envelope = await _published_envelope(runtime_lane="dev", member="memberone")
    wire = json.loads(WIRE_FILE.read_text())
    assert envelope["member"] == "memberone"
    assert {k for k in envelope if k != "_signature"} <= set(
        wire["rebuild_requested_fields"]
    )


async def test_golden_delegation_member_key_is_carried() -> None:
    """The agent's delegation member key, kind then host, passes through whole."""
    envelope = await _published_envelope(
        runtime_lane="dev", member="delegation:hosttwo"
    )
    assert envelope["member"] == "delegation:hosttwo"


async def test_control_empty_member_is_absent() -> None:
    """A command without a member publishes no key, so an implementation that always emits it fails."""
    envelope = await _published_envelope()
    assert "member" not in envelope


def test_error_member_off_the_dev_lane_rejected() -> None:
    with pytest.raises(ValidationError):
        request(runtime_lane="lane-a", member="memberone")


def test_error_malformed_member_rejected() -> None:
    for bad in ("MEMBERONE", "m e", "memberone/../x"):
        with pytest.raises(ValidationError):
            ModelBranchDeployCommandRequest(
                correlation_id="00000000-0000-0000-0000-000000000001",
                mode="deploy",
                runtime_lane="dev",
                repo="omnibase_infra",
                pr_number=1,
                git_ref="a" * 40,
                rollback_actor="a",
                rollback_reason="r",
                requested_by="u",
                member=bad,
            )


def test_golden_chain_threads_member() -> None:
    """The full chain carries the member key into the deploy command the agent receives."""
    plant = Plant(**FLOWS["golden"])
    plant.run(orch_request().model_copy(update={"member": "memberone"}))
    assert plant.commands[0]["member"] == "memberone"
    assert plant.completed is not None
    assert plant.completed.outcome == "deployed"
