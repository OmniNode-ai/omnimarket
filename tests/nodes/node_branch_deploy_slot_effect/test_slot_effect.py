# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The slot effect: an open org pull request head is composed on an acquired slot, read and released (OMN-24027)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.models.branch_deploy_slot import ModelBranchDeploySlotRequest
from omnimarket.nodes.node_branch_deploy_slot_effect.adapters.adapter_in_memory_slot import (
    InMemoryOpenHeads,
    InMemoryPreprSlot,
)
from omnimarket.nodes.node_branch_deploy_slot_effect.handlers.handler_branch_deploy_slot import (
    HandlerBranchDeploySlot,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
OTHER = "c" * 40


def slot_request(
    repo: str = "omnimarket", pr: int = 7700, head: str = HEAD
) -> ModelBranchDeploySlotRequest:
    return ModelBranchDeploySlotRequest(
        correlation_id=uuid4(),
        repo=repo,
        pr_number=pr,
        head_sha=head,
        requested_by="lane-test",
        reason="branch deploy of an omnimarket pull request head",
    )


def handler(
    slot: InMemoryPreprSlot, heads: InMemoryOpenHeads | None = None
) -> HandlerBranchDeploySlot:
    return HandlerBranchDeploySlot(
        slot=slot,
        open_heads=heads or InMemoryOpenHeads({"omnimarket": {7700: HEAD}}),
    )


def test_open_pull_request_head_is_composed_read_and_released() -> None:
    slot = InMemoryPreprSlot(slot=2, ready=True, composed_commit=HEAD)
    result = handler(slot).handle(slot_request())
    assert result.status == "read"
    assert result.reading is not None
    assert result.reading.slot == 2
    assert result.reading.ready is True
    assert result.reading.composed_commit == HEAD
    assert result.released is True
    assert [c[0] for c in slot.calls] == [
        "acquire",
        "compose",
        "read_ready",
        "read_descriptor",
        "release",
    ]
    assert slot.calls[1][1:] == (2, "omnimarket", HEAD)


@pytest.mark.parametrize(
    ("repo", "pr", "head", "heads"),
    [
        ("omnimarket", 7700, HEAD, {"omnimarket": {}}),  # merged or closed: not open
        ("omnimarket", 7700, OTHER, {"omnimarket": {7700: HEAD}}),  # not the open head
        ("omnimarket", 7701, HEAD, {"omnimarket": {7700: HEAD}}),  # another number
        (
            "omnibase_infra",
            7700,
            HEAD,
            {"omnibase_infra": {7700: HEAD}},
        ),  # not routed here
    ],
)
def test_a_head_that_is_not_an_open_org_pull_request_is_refused(
    repo: str, pr: int, head: str, heads: dict[str, dict[int, str]]
) -> None:
    slot = InMemoryPreprSlot(slot=1, ready=True, composed_commit=head)
    result = handler(slot, InMemoryOpenHeads(heads)).handle(
        slot_request(repo, pr, head)
    )
    assert result.status == "refused"
    assert result.reading is None
    assert result.released is False
    assert slot.calls == []


def test_an_unreadable_pull_request_listing_is_refused_not_composed() -> None:
    slot = InMemoryPreprSlot(slot=1, ready=True, composed_commit=HEAD)
    result = handler(slot, InMemoryOpenHeads({}, error="state unreadable")).handle(
        slot_request()
    )
    assert result.status == "refused"
    assert "unreadable" in result.detail
    assert slot.calls == []


def test_the_slot_is_released_when_compose_fails() -> None:
    slot = InMemoryPreprSlot(
        slot=1, ready=True, composed_commit=HEAD, fail_at="compose"
    )
    result = handler(slot).handle(slot_request())
    assert result.status == "failed"
    assert result.reading is None
    assert result.released is True
    assert [c[0] for c in slot.calls] == ["acquire", "compose", "release"]


def test_a_slot_that_is_not_ready_is_read_as_not_ready_and_released() -> None:
    slot = InMemoryPreprSlot(slot=1, ready=False, composed_commit=HEAD)
    result = handler(slot).handle(slot_request())
    assert result.status == "read"
    assert result.reading is not None
    assert result.reading.ready is False
    assert result.released is True


def test_no_slot_free_fails_without_a_release() -> None:
    slot = InMemoryPreprSlot(
        slot=1, ready=True, composed_commit=HEAD, fail_at="acquire"
    )
    result = handler(slot).handle(slot_request())
    assert result.status == "failed"
    assert result.released is False
    assert [c[0] for c in slot.calls] == ["acquire"]
