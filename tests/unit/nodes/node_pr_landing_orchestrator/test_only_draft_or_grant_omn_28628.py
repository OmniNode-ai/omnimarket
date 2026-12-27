# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a draft or a grant stops the landing workflow's merge (OMN-28628).

A HOLD row and a hold word in the title or a label are read, named in the record
of the decision, and stop nothing. A grant is a PR into ``main`` of an
operator-gated repository.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubOperation,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import (
    EnumPrLandingState,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    EnumPrLandingFactState,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers.handler_pr_landing_reducer import (
    HandlerPrLandingReducer,
)
from tests.unit.nodes.node_pr_landing_orchestrator import (
    test_pr_landing_gate_facts_omn_20866 as gate,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    FixedGateFacts,
    admit_goal,
    answer,
    only_request,
    requests_in,
)

pytestmark = pytest.mark.unit

_PR = 3639
_ROW_ID = "2026-10-10T16:00:00Z-some-lane"
_ARM = EnumPrLandingGithubOperation.ARM_AUTO_MERGE


def _handler(
    facts: FixedGateFacts, *, grant_repo: bool = False
) -> tuple[HandlerPrLandingOrchestrator, InMemoryPrLandingRowStore]:
    store = InMemoryPrLandingRowStore()
    config = load_contract_config()
    if grant_repo:
        # The same green canary PR, its repository needing a grant for dev.
        config = replace(config, grant_free_repos=frozenset(), grant_base="dev")
    return (
        HandlerPrLandingOrchestrator(
            reducer=HandlerPrLandingReducer(),
            arm_gate=HandlerPrArmGate(),
            config=config,
            gate_facts=facts,
            store=store,
        ),
        store,
    )


async def _run(
    facts: FixedGateFacts,
    *,
    grant_repo: bool = False,
    goal: bool = True,
    checks_head: str | None = None,
    red: bool = False,
    extra_required: tuple[str, ...] = (),
    **pr: Any,
) -> tuple[list[Any], list[Any]]:
    """omnimarket#3639's recorded green head through the whole leg.

    Returns every emitted record and the arm requests among them.
    """
    handler, _ = _handler(facts, grant_repo=grant_repo)
    recorded = gate._recorded(_PR)
    head = recorded["head_sha"]
    read = only_request(await handler.handle(gate._observed(_PR, head)))
    if goal:
        await admit_goal(handler, gate.CANARY, _PR, head)
    state = gate._pr_state(_PR, head).model_copy(update=pr)
    emitted = list(await handler.handle(answer(read, pr_state=state)))
    heads = [
        r
        for r in requests_in(emitted)
        if r.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
    ]
    if heads:
        if red:
            recorded = dict(recorded)
            body = dict(recorded["check_runs_body"])
            body["check_runs"] = [
                {**c, "conclusion": "failure"}
                if c["name"] in recorded["required_contexts"]
                else c
                for c in body["check_runs"]
            ]
            recorded["check_runs_body"] = body
        recorded = {
            **recorded,
            "required_contexts": [*recorded["required_contexts"], *extra_required],
        }
        reply = gate._head_checks_answer(heads[0], recorded)
        if checks_head is not None:
            reply = reply.model_copy(update={"head_sha": checks_head})
        emitted += list(await handler.handle(reply))
    return emitted, [r for r in requests_in(emitted) if r.operation is _ARM]


def _passing() -> FixedGateFacts:
    return FixedGateFacts(pass_every_head=True)


@pytest.mark.parametrize(
    "hold",
    [
        pytest.param(gate._hold("omnimarket#3639"), id="number"),
        pytest.param(gate._hold(None, repo="omnimarket"), id="repository"),
        pytest.param(
            gate._hold(None).model_copy(
                update={"raw_row": f"HOLD | id={_ROW_ID} | stop omnimarket#3639"}
            ),
            id="first_line",
        ),
    ],
)
async def test_hold_row_stops_no_merge_in_the_gate(hold: Any) -> None:
    emitted, arms = await _run(FixedGateFacts(holds=(hold,), pass_every_head=True))
    assert len(arms) == 1
    (ready,) = [
        t for t in gate._transitions(emitted) if t.to_state is EnumPrLandingState.READY
    ]
    assert ready.withheld_reason is None
    assert ready.holds_without_force == (f"hold_row:{_ROW_ID}",)


@pytest.mark.parametrize(
    ("pr", "marker"),
    [
        pytest.param(
            {"title": "feat(OMN-20866): WIP gate facts"},
            "title_marker:WIP",
            id="title",
        ),
        pytest.param(
            {"labels": ("do-not-merge",)}, "label_marker:do-not-merge", id="label"
        ),
    ],
)
async def test_marker_stops_no_merge_when_the_pr_is_read(
    pr: dict[str, Any], marker: str
) -> None:
    emitted, arms = await _run(_passing(), **pr)
    assert len(arms) == 1
    moved = gate._transitions(emitted)
    assert EnumPrLandingState.PARKED not in [t.to_state for t in moved]
    assert moved
    assert all(t.holds_without_force == (marker,) for t in moved)


async def test_only_draft_or_grant_holds_a_marked_draft_not_the_marker() -> None:
    emitted, arms = await _run(_passing(), draft=True, labels=("do-not-merge",))
    assert arms == []
    assert gate._transitions(emitted)[-1].to_state is EnumPrLandingState.PARKED


async def test_only_draft_or_grant_holds_a_draft() -> None:
    emitted, arms = await _run(_passing(), draft=True)
    assert arms == []
    assert gate._transitions(emitted)[-1].to_state is EnumPrLandingState.PARKED


async def test_only_draft_or_grant_holds_a_grant() -> None:
    emitted, arms = await _run(_passing(), grant_repo=True)
    assert arms == []
    last = gate._transitions(emitted)[-1]
    assert last.to_state is EnumPrLandingState.CHECKS_PENDING
    assert last.withheld_reason is not None
    assert last.withheld_reason.startswith("grant_required:")


@pytest.mark.parametrize(
    ("facts", "kwargs", "reason"),
    [
        pytest.param(FixedGateFacts(), {}, "lab_pass_missing", id="no_lab_proof"),
        pytest.param(
            FixedGateFacts(unreadable="down"),
            {},
            "ledger_holds_unknown",
            id="unread_facts",
        ),
        pytest.param(_passing(), {"goal": False}, "goal_unknown", id="no_goal"),
        pytest.param(_passing(), {"red": True}, None, id="red_check"),
        pytest.param(
            _passing(), {"extra_required": ("never ran",)}, None, id="unread_check"
        ),
        pytest.param(_passing(), {"checks_head": "b" * 40}, None, id="other_head"),
    ],
)
async def test_only_draft_or_grant_holds_and_the_other_stops_stay(
    facts: FixedGateFacts, kwargs: dict[str, Any], reason: str | None
) -> None:
    emitted, arms = await _run(facts, **kwargs)
    assert arms == []
    if reason is not None:
        last = gate._transitions(emitted)[-1]
        assert last.withheld_reason is not None
        assert last.withheld_reason.startswith(reason)


def test_only_draft_or_grant_holds_main_of_a_repository_not_named() -> None:
    config = load_contract_config()
    for repo in ("OmniNode-ai/onex_change_control", "OmniNode-ai/unnamed"):
        assert config.requires_grant(repo, "main")
        assert config.requires_grant(repo, None)
        assert not config.requires_grant(repo, "dev")
    assert not config.requires_grant(gate.CANARY, "main")


class UnreadLab(FixedGateFacts):
    """The HOLD rows are read; the lab proof projection is not."""

    async def read(self, *read: Any) -> Any:
        facts = await super().read(*read)
        return facts.model_copy(
            update={"lab_state": EnumPrLandingFactState.UNKNOWN, "lab_passes": ()}
        )


async def test_only_draft_or_grant_holds_and_an_unread_lab_proof_still_stops() -> None:
    emitted, arms = await _run(UnreadLab(pass_every_head=True))
    assert arms == []
    last = gate._transitions(emitted)[-1]
    assert last.withheld_reason is not None
    assert last.withheld_reason.startswith("lab_pass_unknown")
