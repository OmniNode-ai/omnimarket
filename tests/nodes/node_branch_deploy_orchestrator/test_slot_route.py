# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An omnimarket pull request head goes to a pre-PR slot, a merged ref to the dev lane (OMN-24027).

The slot answers through the real slot effect handler over in-memory ports. The dev lane path is the existing
golden chain; here it only proves the slot is not touched by a ref that is already merged.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_branch_deploy_slot_effect.adapters.adapter_in_memory_slot import (
    InMemoryOpenHeads,
    InMemoryPreprSlot,
)
from tests.nodes.node_branch_deploy_orchestrator.support import (
    FLOWS,
    HEAD,
    OTHER,
    Plant,
    request,
)

pytestmark = pytest.mark.unit

SLOT_REQUESTED = "onex.cmd.omnimarket.branch-deploy-slot-requested.v1"
COMMAND = "onex.cmd.omnimarket.branch-deploy-command-requested.v1"
STEP = "onex.evt.omnimarket.host-install-step.v1"
DONE = "onex.evt.omnimarket.branch-deploy-completed.v1"


def omnimarket_plant(
    slot: InMemoryPreprSlot, heads: dict[int, str] | None = None
) -> Plant:
    return Plant(
        slot=slot,
        open_heads=InMemoryOpenHeads(
            {"omnimarket": {7700: HEAD} if heads is None else heads}
        ),
    )


def test_an_omnimarket_head_is_routed_to_the_slot_and_answers_with_the_slot_reading() -> (
    None
):
    slot = InMemoryPreprSlot(slot=2, ready=True, composed_commit=HEAD)
    plant = omnimarket_plant(slot)
    plant.run(request(repo="omnimarket", pr_number=7700))
    assert [t for t, _ in plant.log] == [SLOT_REQUESTED, DONE]
    assert len(plant.slot_requests) == 1
    assert plant.slot_requests[0].head_sha == HEAD
    assert plant.commands == []
    assert plant.records == []
    assert plant.completed is not None
    assert plant.completed.outcome == "deployed"
    assert plant.completed.observed_sha == HEAD
    assert plant.completed.slot is not None
    assert plant.completed.slot.status == "read"
    assert plant.completed.slot.reading is not None
    assert plant.completed.slot.reading.slot == 2
    assert plant.completed.slot.released is True
    assert [c[0] for c in slot.calls][-1] == "release"


def test_a_slot_that_composed_another_commit_ends_failed() -> None:
    slot = InMemoryPreprSlot(slot=1, ready=True, composed_commit=OTHER)
    plant = omnimarket_plant(slot)
    plant.run(request(repo="omnimarket", pr_number=7700))
    assert plant.completed is not None
    assert plant.completed.outcome == "failed"
    assert plant.completed.observed_sha == OTHER
    assert plant.completed.slot is not None
    assert plant.completed.slot.released is True


def test_a_slot_that_is_not_ready_ends_failed() -> None:
    slot = InMemoryPreprSlot(slot=1, ready=False, composed_commit=HEAD)
    plant = omnimarket_plant(slot)
    plant.run(request(repo="omnimarket", pr_number=7700))
    assert plant.completed is not None
    assert plant.completed.outcome == "failed"
    assert "not ready" in plant.completed.detail


def test_a_head_that_is_not_an_open_org_pull_request_is_refused_and_acquires_no_slot() -> (
    None
):
    slot = InMemoryPreprSlot(slot=1, ready=True, composed_commit=HEAD)
    plant = omnimarket_plant(slot, heads={})
    plant.run(request(repo="omnimarket", pr_number=7700))
    assert [t for t, _ in plant.log] == [SLOT_REQUESTED, DONE]
    assert plant.completed is not None
    assert plant.completed.outcome == "failed"
    assert plant.completed.slot is not None
    assert plant.completed.slot.status == "refused"
    assert slot.calls == []
    assert plant.commands == []


def test_a_merged_ref_keeps_the_dev_lane_path_and_never_touches_a_slot() -> None:
    slot = InMemoryPreprSlot(slot=1, ready=True, composed_commit=HEAD)
    plant = Plant(
        slot=slot,
        open_heads=InMemoryOpenHeads({}),
        **{k: list(v) for k, v in FLOWS["golden"].items()},
    )
    plant.run(request())
    assert plant.completed is not None
    assert plant.completed.outcome == "deployed"
    assert plant.completed.slot is None
    assert plant.slot_requests == []
    assert slot.calls == []
    assert COMMAND in [t for t, _ in plant.log]
    assert SLOT_REQUESTED not in [t for t, _ in plant.log]
