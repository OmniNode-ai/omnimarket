# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pr-form omnimarket head runs on a pre-PR slot, not the dev lane (OMN-26637).

The agent builds from its infra clone and stages omnimarket from dev tags only, so the fence of OMN-26781 refused every
omnimarket head. The pr form of omnimarket now goes through the slot port and answers the slot descriptor; the fence
stays for every other sibling, and nothing is published or tagged on this path.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_branch_deploy_command_effect.handlers.handler_branch_deploy_command import (
    BUILD_REPOSITORY,
    HandlerBranchDeployCommand,
)
from omnimarket.nodes.node_branch_deploy_command_effect.models.model_prepr_slot_reading import (
    ModelPreprSlotReading,
)
from tests.nodes.node_branch_deploy_command_effect.support import (
    HEAD,
    SIGNING_ENV,
    SIGNING_KEY,
    FakeBus,
    overlay,
    request,
)

pytestmark = pytest.mark.unit

DESCRIPTOR = json.dumps(
    {
        "schema": "onex.prepr.slot-descriptor.v1",
        "slot": 1,
        "compose_project": "slot-project-1",
        "composed": {"omnimarket": {"commit": HEAD, "image_id": "sha256:1"}},
    }
)


class FakeSlot:
    """The slot port with a fixed reading; records each bring-up."""

    def __init__(self, reading: ModelPreprSlotReading) -> None:
        self.reading = reading
        self.calls: list[tuple[int, str, str]] = []

    async def bring_up(
        self, *, pr_number: int, head: str, reason: str
    ) -> ModelPreprSlotReading:
        self.calls.append((pr_number, head, reason))
        return self.reading


@pytest.fixture(autouse=True)
def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SIGNING_ENV, SIGNING_KEY)


def _slot() -> FakeSlot:
    return FakeSlot(ModelPreprSlotReading(status="read", slot_descriptor=DESCRIPTOR))


async def test_prform_omnimarket_head_is_slotted_and_names_the_slot() -> None:
    bus, slot = FakeBus(), _slot()
    handler = HandlerBranchDeployCommand(
        event_bus=bus, overlay=overlay(), prepr_slot=slot
    )
    result = await handler.handle(request(mode="deploy", repo="omnimarket"))

    assert result.status == "slotted"
    assert json.loads(result.slot_descriptor)["compose_project"] == "slot-project-1"
    assert slot.calls == [(5917, HEAD, "reason-a")]


async def test_prform_omnimarket_publishes_nothing_and_mints_no_dev_tag() -> None:
    bus, slot = FakeBus(), _slot()
    handler = HandlerBranchDeployCommand(
        event_bus=bus, overlay=overlay(), prepr_slot=slot
    )
    await handler.handle(request(mode="deploy", repo="omnimarket"))

    assert bus.published == []
    assert not [name for name in dir(slot) if "tag" in name]


async def test_slot_that_did_not_come_up_is_refused_with_its_reason() -> None:
    slot = FakeSlot(ModelPreprSlotReading(status="refused", detail="no free slot"))
    handler = HandlerBranchDeployCommand(
        event_bus=FakeBus(), overlay=overlay(), prepr_slot=slot
    )
    result = await handler.handle(request(mode="deploy", repo="omnimarket"))

    assert result.status == "refused"
    assert "no free slot" in result.detail
    assert result.slot_descriptor == ""


async def test_other_sibling_pr_head_is_still_refused() -> None:
    bus, slot = FakeBus(), _slot()
    handler = HandlerBranchDeployCommand(
        event_bus=bus, overlay=overlay(), prepr_slot=slot
    )
    result = await handler.handle(request(mode="deploy", repo="omniclaude"))

    assert result.status == "refused"
    assert BUILD_REPOSITORY in result.detail
    assert slot.calls == []
    assert bus.published == []


async def test_build_repository_pr_head_still_publishes_not_slotted() -> None:
    bus, slot = FakeBus(), _slot()
    handler = HandlerBranchDeployCommand(
        event_bus=bus, overlay=overlay(), prepr_slot=slot
    )
    result = await handler.handle(request(mode="deploy", repo=BUILD_REPOSITORY))

    assert result.status == "published"
    assert slot.calls == []
