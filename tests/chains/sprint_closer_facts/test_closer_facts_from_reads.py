# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every fact the closer hands the decision node comes from a live read; an unread one arrives unread (OMN-28273).

One case per source. The decision request is captured at the node's entry, so each case shows both what arrived
and that no Done was written.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.dod_closeout_sweep import (
    ModelDodCloseoutDecisionRequest,
    ModelDodCloseoutDecisionResult,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.handler_dod_closeout_sweep import (
    HandlerDodCloseoutSweep,
)
from tests.nodes.node_sprint_closer_effect.closeout_seam import (
    CLOSER_ACTOR,
    DESCRIPTION,
    MERGED_REF,
    TICKET,
    Dod,
    Linear,
    World,
    assert_done,
    assert_held,
    watcher_pr,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[ModelDodCloseoutDecisionRequest]:
    seen: list[ModelDodCloseoutDecisionRequest] = []
    real = HandlerDodCloseoutSweep.handle

    def spy(
        self: HandlerDodCloseoutSweep, request: ModelDodCloseoutDecisionRequest
    ) -> ModelDodCloseoutDecisionResult:
        seen.append(request)
        return real(self, request)

    monkeypatch.setattr(HandlerDodCloseoutSweep, "handle", spy)
    return seen


def _one(asked: list[ModelDodCloseoutDecisionRequest]) -> Any:
    assert len(asked) == 1, "the closer did not ask the decision node"
    return asked[0]


def test_closer_facts_from_reads_all_read(
    world: World, asked: list[ModelDodCloseoutDecisionRequest]
) -> None:
    linear = Linear(
        DESCRIPTION + f"\nLanded in {MERGED_REF}\n",
        children=(("OMN-2", "completed"),),
    )
    assert_done(world.run(linear), linear)
    request = _one(asked)
    facts = request.guard_facts
    assert [c.ticket_id for c in facts.children] == ["OMN-2"]
    assert facts.attachment_urls == ()
    assert facts.state_history == ()
    assert facts.closer_actor_id == CLOSER_ACTOR
    assert [(p.number, p.state) for p in facts.pull_requests] == [(7, "merged")]
    assert facts.excluded_ticket_ids == ()
    assert request.all_prs_merged is True
    assert request.runtime_proof.change_sha == world.sha
    assert (request.total_checks, request.behavior_proving_count) == (1, 1)
    assert request.bound_criteria == ["AC1"]


def test_closer_facts_from_reads_children_and_attachments_unread(
    world: World, asked: list[ModelDodCloseoutDecisionRequest]
) -> None:
    linear = Linear(broken=("relations",))
    assert_held(world.run(linear), linear, "children:unread", "cited-prs:unread")
    facts = _one(asked).guard_facts
    assert facts.children is None
    assert facts.attachment_urls is None


def test_closer_facts_from_reads_history_unread(
    world: World, asked: list[ModelDodCloseoutDecisionRequest]
) -> None:
    linear = Linear(broken=("history",))
    assert_held(world.run(linear), linear, "history:unread")
    assert _one(asked).guard_facts.state_history is None


def test_closer_facts_from_reads_writer_unread(
    world: World, asked: list[ModelDodCloseoutDecisionRequest]
) -> None:
    world.store_verdict(total_checks=2, verified_count=2)
    linear = Linear(reopened=True, broken=("writer",))
    assert_held(world.run(linear), linear, "history:closer-unread")
    assert _one(asked).guard_facts.closer_actor_id == ""


@pytest.mark.parametrize("how", ["absent", "stale"])
def test_closer_facts_from_reads_watcher_unread(
    world: World, asked: list[ModelDodCloseoutDecisionRequest], how: str
) -> None:
    if how == "absent":
        world.watcher_path.unlink()
    else:
        text = world.watcher_path.read_text(encoding="utf-8")
        world.watcher_path.write_text(
            text.replace('"last_tick": "20', '"last_tick": "19'), encoding="utf-8"
        )
    linear = Linear()
    assert_held(world.run(linear), linear, "PR watcher state was not read")
    request = _one(asked)
    assert request.guard_facts.pull_requests is None
    assert request.all_prs_merged is False


def test_closer_facts_from_reads_repository_unread(
    world: World, asked: list[ModelDodCloseoutDecisionRequest]
) -> None:
    shutil.rmtree(world.clone)
    linear = Linear()
    assert_held(world.run(linear), linear, "merges of omnimarket were not read")
    request = _one(asked)
    assert request.all_prs_merged is False
    assert request.runtime_proof is None


def test_closer_facts_from_reads_verifier_counters_unread(
    world: World, asked: list[ModelDodCloseoutDecisionRequest]
) -> None:
    linear = Linear()
    outcome = world.run(linear, dod=Dod(world.sha, state_unread=True))
    assert_held(outcome, linear, "dod_verify counters were not read")
    request = _one(asked)
    assert request.total_checks == 0
    assert request.bound_criteria == []


def test_closer_facts_from_reads_open_pull_request_naming_the_ticket(
    world: World, asked: list[ModelDodCloseoutDecisionRequest]
) -> None:
    world.watcher(
        watcher_pr(7, "MERGED", f"fix({TICKET}): the work"),
        watcher_pr(8, "OPEN", f"fix({TICKET}): the rest"),
    )
    linear = Linear()
    assert_held(world.run(linear), linear, "pr:unmerged")
    assert _one(asked).all_prs_merged is False
