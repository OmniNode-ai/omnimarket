# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No worker instruction merges the base into a head with no conflict and no base repair (OMN-27903 AC5).

A merge of the base makes a new head, which voids the head's Lab proof: the merge gate accepts only a Lab line naming the
exact head. So the base is merged only for a real conflict, or for a red the base has repaired (a failed check of the
head reads success at the base tip, completed after the head's failure). This judges the texts OmniMarket hands a
worker: the escalation briefs, the conflict briefs, the lane work loop's base-inherited action and the CI verdict's
stuck-check-suite line. The bounded paragraphs are read from the node that emits them.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from omnimarket.nodes.node_ci_state_verdict_compute.handlers.handler_ci_state_verdict import (
    HandlerCiStateVerdict,
)
from omnimarket.nodes.node_ci_state_verdict_compute.models.model_ci_state_verdict import (
    ModelCiStateVerdictRequest,
)
from omnimarket.nodes.node_lane_work_reducer.handlers.handler_lane_work_reducer import (
    HandlerLaneWorkReducer,
)
from omnimarket.nodes.node_lane_work_reducer.models.model_lane_work_fold_input import (
    ModelLaneWorkFoldInput,
)
from omnimarket.nodes.node_lane_work_reducer.models.model_lane_work_reducer_config import (
    ModelLaneWorkReducerConfig,
)
from omnimarket.nodes.node_pr_landing_class_plan_compute.handlers.handler_pr_landing_class_plan import (
    stale_memory_next,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    HandlerPrLandingDecision,
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingBriefClass,
    EnumLandingDegradedReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    BRIEF_INSTRUCTIONS,
    CAUSE_PUSH_RULE,
    PUSH_RULE,
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingRepoChecks,
    ModelLandingRepoHead,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_lab_line import (
    ModelLandingLabLineFact,
)
from omnimarket.nodes.node_pr_landing_escalation_plan_compute.handlers.handler_landing_blocked_head import (
    ESCALATION_CONFLICT,
    ESCALATION_DECIDE,
    ESCALATION_DECIDE_COLLABORATOR,
    ESCALATION_PUSH_RULE,
    ESCALATION_TRIAGE,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_next_stale_step import (
    HandlerNextStaleStep,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_stale_step_facts import (
    ModelStaleStepFacts,
)
from tests.unit.nodes.node_pr_landing_decision_compute.landing_world import (
    LandingWorld,
)

pytestmark = pytest.mark.unit

# A clause that tells a worker to take the base into the head.
_MERGES_BASE = re.compile(
    r"\bmerg(?:e|ing) (?:origin/\S+|the (?:base|landing)\b)|\bupdate-branch\b"
    r"|\bbring (?:the branch|the head|it) up to date\b"
    r"|(?<!never )\brebas(?:e|ing)\b[^.;]*\bonto\b",
    re.IGNORECASE,
)
# A branch that requires the head up to date is outside AC5.
_STRICT_BRANCH = re.compile(
    r"landing branch requires the head up to date", re.IGNORECASE
)
# What allows it: a conflict, or a success at the base tip that came after the head's failure.
_CONFLICT = re.compile(r"\bconflict", re.IGNORECASE)
_BASE_REPAIR = re.compile(
    r"success at the base tip\b.*\bafter this head's (?:run of it )?fail",
    re.IGNORECASE | re.DOTALL,
)
# A clause that forbids the merge is not an instruction to merge.
_FORBIDS = re.compile(r"\b(?:never|not)\b[^.;]*\bmerg", re.IGNORECASE)

OLD_INSTRUCTION = (
    "When the same check name reads success at the base tip and this head's run of it is older than that tip, merge "
    "origin/{base} into the branch and push (fix_submitted)."
)
OLD_DECIDE_CLAUSE = "merge origin/{base} into the branch and resolve it (fix_submitted)"


def unconditional_base_merges(text: str) -> list[str]:
    """Each clause of ``text`` that orders a base merge and names neither a conflict nor a later base repair."""
    clauses = [c.strip() for c in re.split(r"(?<=[.;])\s+|\n", text) if c.strip()]
    return [
        clause
        for clause in clauses
        if _MERGES_BASE.search(clause)
        and not _FORBIDS.search(clause)
        and not _CONFLICT.search(clause)
        and not _BASE_REPAIR.search(clause)
        and not _STRICT_BRANCH.search(clause)
    ]


@pytest.mark.parametrize(
    "planted",
    [
        OLD_INSTRUCTION,
        OLD_DECIDE_CLAUSE,
        "Bring the branch up to date with its base and push.",
        "take a fresh head: rebase onto the base",
    ],
)
def test_the_old_instruction_is_refused(planted: str) -> None:
    """The control: the text a head with no conflict and no base repair was given is caught."""
    assert unconditional_base_merges(planted) == [planted]


@pytest.mark.parametrize(
    "text",
    [
        ESCALATION_TRIAGE,
        ESCALATION_DECIDE,
        ESCALATION_CONFLICT,
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.CONFLICT_MECHANICAL],
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.CONFLICT_SUBSTANTIVE],
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.REAL_RED],
        BRIEF_INSTRUCTIONS[EnumLandingBriefClass.CASCADE_RED],
        *(
            text
            for brief, text in BRIEF_INSTRUCTIONS.items()
            if brief
            not in (
                EnumLandingBriefClass.CONFLICT_MECHANICAL,
                EnumLandingBriefClass.CONFLICT_SUBSTANTIVE,
                EnumLandingBriefClass.REAL_RED,
                EnumLandingBriefClass.CASCADE_RED,
            )
        ),
        ESCALATION_DECIDE_COLLABORATOR,
        ESCALATION_PUSH_RULE,
        PUSH_RULE,
        CAUSE_PUSH_RULE,
    ],
    ids=[
        "triage",
        "decide",
        "conflict",
        "conflict-mechanical",
        "conflict-substantive",
        "real-red",
        "cascade-red",
        *(
            brief.value
            for brief in BRIEF_INSTRUCTIONS
            if brief
            not in (
                EnumLandingBriefClass.CONFLICT_MECHANICAL,
                EnumLandingBriefClass.CONFLICT_SUBSTANTIVE,
                EnumLandingBriefClass.REAL_RED,
                EnumLandingBriefClass.CASCADE_RED,
            )
        ),
        "decide-collaborator",
        "escalation-push-rule",
        "push-rule",
        "cause-push-rule",
    ],
)
def test_a_worker_brief_merges_the_base_only_for_a_conflict_or_a_repair(
    text: str,
) -> None:
    assert unconditional_base_merges(text) == []


@pytest.mark.parametrize(
    "text", [ESCALATION_TRIAGE, ESCALATION_DECIDE], ids=["triage", "decide"]
)
def test_an_escalation_brief_keeps_the_head_otherwise(text: str) -> None:
    assert "Otherwise never merge the base" in text
    assert "voids the head's Lab line" in text
    assert "rerun the failed jobs and keep the head" in text


def test_the_behind_brief_keeps_the_head_where_the_branch_is_not_strict() -> None:
    text = BRIEF_INSTRUCTIONS[EnumLandingBriefClass.BEHIND]
    assert "Otherwise never merge the base unless" in text
    assert "rerun the failed jobs and keep the head" in text


def test_the_base_inherited_action_waits_for_the_base_repair() -> None:
    handler = HandlerLaneWorkReducer()
    config = ModelLaneWorkReducerConfig(help_tiers=())
    state = handler.initial_state("red", config=config)
    result = handler.reduce(
        state,
        ModelLaneWorkFoldInput(kind="log_read", red_kind="base_inherited"),
        "2026-12-27T00:00:00Z",
        config,
    )
    (intent,) = result.intents
    assert intent.name == "merge_base_and_commit"
    assert intent.inputs["do"] == (
        "merge the base branch, commit, only for a conflict or when a failed check reads success at the base tip "
        "after this head's failure; otherwise rerun the failed jobs and keep the head"
    )
    assert unconditional_base_merges(str(intent.inputs["do"])) == []


def test_a_stuck_check_suite_does_not_order_a_base_update() -> None:
    sha = "a" * 40
    payload: dict[str, Any] = {
        "operation": "live",
        "full": "OmniNode-ai/omnimarket",
        "number": "42",
        "now": "2026-10-09T12:00:00Z",
        "live_flag": True,
        "pr": {
            "headRefOid": sha,
            "isDraft": False,
            "baseRefName": "dev",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "BLOCKED",
            "autoMergeRequest": None,
            "updatedAt": "2026-10-09T11:00:00Z",
            "state": "OPEN",
            "labels": [],
        },
        "required": {"CI Summary": "ruleset"},
        "check_runs": [
            {
                "id": 1,
                "name": "CI Summary",
                "status": "completed",
                "conclusion": "success",
                "started_at": "2026-10-09T11:00:00Z",
                "completed_at": "2026-10-09T11:05:00Z",
                "details_url": "https://github.com/o/r/actions/runs/9/job/8",
                "suite": 5,
            }
        ],
        "check_runs_total": 1,
        "check_suites": [
            {
                "id": 77,
                "app": "codecov",
                "status": "queued",
                "conclusion": None,
                "created_at": "2026-10-09T09:00:00Z",
                "updated_at": "2026-10-09T09:00:00Z",
            }
        ],
        "check_suites_read": True,
    }
    result = HandlerCiStateVerdict().handle(ModelCiStateVerdictRequest(**payload))
    (line,) = [x for x in result.stdout_lines if "STUCK-CHECK-SUITE" in x]
    assert unconditional_base_merges(line) == [], line
    assert line.endswith("take a fresh head with an empty commit, never a base merge")


PR = "acme/plugins#1"


def _tick(prs: list[dict[str, Any]], lab: str | None, **extra: Any) -> Any:
    """One decision tick over ``prs``; ``lab`` sets each Lab line: "head", "older" or None (no fact)."""
    world = LandingWorld({"id": "omn27903", "world": {"prs": prs}})
    world.tick = 1
    facts = world.facts()
    rows = []
    for row in facts.prs:
        update: dict[str, Any] = dict(extra)
        if lab is not None:
            named = row.head_sha if lab == "head" else "f" * 40
            update["lab_line"] = ModelLandingLabLineFact(named_head=named)
        rows.append(row.model_copy(update=update))
    return decide_landing(facts.model_copy(update={"prs": tuple(rows)}))


def _stale_copy() -> list[dict[str, Any]]:
    return [
        {
            "pr": PR,
            "ci": "green",
            "cancelled_checks": ["unit"],
            "merge_state": "blocked",
        }
    ]


def _kinds(decision: ModelLandingDecision) -> list[EnumLandingActionKind]:
    return [a.kind for a in decision.actions]


def test_the_stale_refresh_keeps_a_head_that_carries_a_lab_line() -> None:
    decision = _tick(_stale_copy(), "head")
    assert EnumLandingActionKind.UPDATE_BRANCH not in _kinds(decision)
    assert [(d.reason, d.subject) for d in decision.degraded] == [
        (EnumLandingDegradedReason.STALE_REFRESH_EXHAUSTED, PR)
    ]


@pytest.mark.parametrize("lab", [None, "older"], ids=["no-fact", "older-head"])
def test_the_stale_refresh_still_updates_a_head_with_no_lab_line(
    lab: str | None,
) -> None:
    """The control: only a Lab line naming this head keeps it; the refresh is counted."""
    decision = _tick(_stale_copy(), lab)
    assert _kinds(decision) == [EnumLandingActionKind.UPDATE_BRANCH]
    (record,) = [r for r in decision.next_state.records if r.pr == PR]
    assert record.stale_refreshes == 1


def test_the_class_plan_counts_each_stale_refresh() -> None:
    first = stale_memory_next(None, "a" * 40, "update_branch", now="t1")
    second = stale_memory_next(first, "b" * 40, "update_branch", now="t2")
    rerun = stale_memory_next(second, "b" * 40, "rerun", now="t3")
    assert (first.refreshes, second.refreshes, rerun.refreshes) == (1, 2, 2)


def _step(kind: str, done: list[str], **lab: Any) -> str | None:
    head = "a" * 40
    mem = {"heads": {head: done}, "refreshes": 0}
    request = ModelStaleStepFacts.model_validate(
        {"kind": kind, "mem": mem, "head": head, **lab}
    )
    step = HandlerNextStaleStep().handle(request).step
    return None if step is None else step.value


@pytest.mark.parametrize("kind", ["rerun", "refresh", "refresh_first"])
def test_the_next_stale_step_reruns_and_keeps_a_lab_line_head(kind: str) -> None:
    assert _step(kind, [], lab_line_head="a" * 40) == "rerun"
    assert _step(kind, ["rerun"], lab_line_head="a" * 40) is None


@pytest.mark.parametrize(
    "lab",
    [
        {},
        {"lab_line_head": "f" * 40},
        {"lab_line_head": "a" * 40, "base_repaired": True},
    ],
    ids=["no-lab-line", "older-head", "base-repaired"],
)
def test_the_next_stale_step_still_updates_otherwise(lab: dict[str, Any]) -> None:
    assert _step("rerun", ["rerun"], **lab) == "update_branch"


@pytest.mark.parametrize(
    ("fields", "brief"),
    [
        ({"ci": "red", "red_class": "product"}, EnumLandingBriefClass.REAL_RED),
        ({"ci": "red", "red_class": "cascade"}, EnumLandingBriefClass.CASCADE_RED),
        (
            {"ci": "green", "merge_state": "conflicting"},
            EnumLandingBriefClass.CONFLICT_MECHANICAL,
        ),
    ],
    ids=["real-red", "cascade-red", "conflict"],
)
def test_the_decision_node_sends_the_brief_unchanged(
    fields: dict[str, Any], brief: EnumLandingBriefClass
) -> None:
    decision = _tick(
        [{"pr": PR, "red_checks": ["unit"], **fields}],
        None,
        red_class=None if fields["ci"] == "green" else fields["red_class"],
    )
    sent = [a.brief for a in decision.actions if a.brief is not None]
    if not sent:  # a cascade is rerun before a worker is sent
        assert brief is EnumLandingBriefClass.CASCADE_RED
        return
    (worker,) = sent
    assert worker.instructions == BRIEF_INSTRUCTIONS[worker.brief_class]
    assert worker.push_rule == PUSH_RULE
    assert unconditional_base_merges(worker.instructions) == []


def test_the_decision_node_sends_the_shared_cause_brief_unchanged() -> None:
    prs = [
        {
            "pr": f"acme/plugins#{n}",
            "ci": "red",
            "red_class": "product",
            "red_checks": ["unit"],
        }
        for n in (1, 2, 3)
    ]
    decision = _tick(prs, None, red_annotations={"unit": "AssertionError: same"})
    (cause,) = [a.cause_brief for a in decision.actions if a.cause_brief is not None]
    assert cause.instructions == BRIEF_INSTRUCTIONS[cause.brief_class]
    assert cause.push_rule == CAUSE_PUSH_RULE
    assert unconditional_base_merges(cause.instructions) == []


def _red_from_older_base_tick(
    lab: str | None, *, merge_state: str = "blocked", repaired: bool | None = None
) -> ModelLandingDecision:
    """A red head lacking the base head, whose one red check reads green at the base tip."""
    world = LandingWorld(
        {
            "id": "omn27903",
            "world": {
                "prs": [
                    {
                        "pr": PR,
                        "ci": "red",
                        "red_class": "product",
                        "red_checks": ["unit"],
                        "merge_state": merge_state,
                    }
                ]
            },
        }
    )
    world.tick = 1
    facts = world.facts()
    (row,) = facts.prs
    update: dict[str, Any] = {"lacks_base_head": True}
    if lab is not None:
        named = row.head_sha if lab == "head" else "f" * 40
        update["lab_line"] = ModelLandingLabLineFact(named_head=named)
    if repaired is not None:
        update["base_repaired"] = repaired
    repo = PR.split("#")[0]
    return HandlerPrLandingDecision().handle(
        facts.model_copy(
            update={
                "prs": (row.model_copy(update=update),),
                "base_heads": (ModelLandingRepoHead(repo=repo, head_sha="b" * 40),),
                "base_green_checks": (
                    ModelLandingRepoChecks(repo=repo, checks=("unit",)),
                ),
            }
        )
    )


def test_a_red_lab_line_head_is_not_updated_from_an_older_base() -> None:
    """A green copy at the base tip with no later-than-the-failure evidence repairs nothing."""
    decision = _red_from_older_base_tick("head")
    assert EnumLandingActionKind.UPDATE_BRANCH not in _kinds(decision)
    (record,) = [r for r in decision.next_state.records if r.pr == PR]
    assert record.update_heads == ()
    assert record.unworked_red_since is None


@pytest.mark.parametrize(
    ("lab", "repaired"),
    [(None, None), ("older", None), ("head", True)],
    ids=["no-fact", "older-head", "base-repaired"],
)
def test_a_red_head_is_still_updated_from_an_older_base(
    lab: str | None, repaired: bool | None
) -> None:
    decision = _red_from_older_base_tick(lab, repaired=repaired)
    assert _kinds(decision) == [EnumLandingActionKind.UPDATE_BRANCH]


def test_a_behind_head_on_a_strict_branch_is_updated_with_a_lab_line() -> None:
    """GitHub reads BEHIND only where the branch must be up to date, which AC5 leaves alone."""
    decision = _red_from_older_base_tick("head", merge_state="behind")
    assert _kinds(decision) == [EnumLandingActionKind.UPDATE_BRANCH]
