# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run whose jobs ended with the draft refusal is never restarted (OMN-20413).

GitHub replays the event a run was started with, so restarting a run that started while the pull
request was a draft ends red again. The planted case is run 52485740508 attempt 2 of omnimarket#9389,
which the landing controller restarted as a ``stale_copy_rerun`` (tick 19658).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_class_plan_compute import (
    HandlerPrLandingClassPlan,
)
from omnimarket.nodes.node_pr_landing_class_plan_compute.models.model_landing_class_plan import (
    ModelLandingClassPlanRequest,
    ModelLandingClassPlanResult,
)

pytestmark = pytest.mark.unit

RUN = "52485740508"
PR = "omnimarket#9389"
HEAD = "53d2fc522754b32370723e86561ead5064d5b556"
WORKFLOWS = Path(__file__).resolve().parents[4] / ".github" / "workflows"
# What the refusal step of this repository's required jobs prints.
DRAFT_END = "This pull request is a draft. Mark it ready for review to run the tests."
OTHER_END = "Process completed with exit code 1."


def _stale(step: str = "rerun_run", short: str = PR, **extra: Any) -> dict[str, Any]:
    ids: dict[str, Any] = {
        "rerun_run": {"run_id": RUN},
        "rerun_cancelled": {"job_id": "900"},
    }.get(step, {})
    return {"short": short, "step": step, "head": HEAD, **ids, **extra}


def _plan(*stale: dict[str, Any], **extra: Any) -> ModelLandingClassPlanResult:
    request = ModelLandingClassPlanRequest.model_validate(
        {
            "now": "2026-12-29T10:22:00+00:00",
            "class_cap": 8,
            "class_reads": 2,
            "stale": list(stale),
            **extra,
        }
    )
    return HandlerPrLandingClassPlan().handle(request)


def test_the_planted_run_is_not_restarted() -> None:
    result = _plan(_stale(run_messages=[DRAFT_END] * 8))
    assert result.plan == ()
    assert result.summary.stale_copy_rerun == ()
    assert [(a.short, a.step, a.run_id) for a in result.refused] == [
        (PR, "rerun_run", RUN)
    ]


def test_one_job_with_the_words_among_others_is_enough() -> None:
    result = _plan(_stale(run_messages=[OTHER_END, DRAFT_END]))
    assert result.plan == ()
    assert [a.run_id for a in result.refused] == [RUN]


def test_a_run_that_ended_otherwise_is_still_restarted() -> None:
    result = _plan(_stale(run_messages=[OTHER_END]))
    assert [a.run_id for a in result.plan] == [RUN]
    assert result.refused == ()


@pytest.mark.parametrize(
    "message",
    [
        "unable to resolve draft state for PR #9390; refusing auto-merge enrollment",
        "The stacked parent pull request is a draft.",
        "This pull request is behind its base branch.",
    ],
)
def test_a_message_that_is_not_the_draft_refusal_is_still_restarted(
    message: str,
) -> None:
    result = _plan(_stale(run_messages=[message]))
    assert [a.run_id for a in result.plan] == [RUN]
    assert result.refused == ()


def test_the_draft_refusal_of_a_later_stale_entry_is_read_too() -> None:
    first = _stale("rerun", short="omnimarket#9390", run_messages=[OTHER_END])
    result = _plan(first, _stale(run_messages=[DRAFT_END]))
    assert [a.short for a in result.plan] == ["omnimarket#9390"]
    assert [a.short for a in result.refused] == [PR]


@pytest.mark.parametrize("step", ["rerun", "rerun_run", "rerun_cancelled"])
def test_every_step_that_restarts_a_run_is_refused(step: str) -> None:
    result = _plan(_stale(step, run_messages=[DRAFT_END]))
    assert result.plan == ()
    assert [a.step for a in result.refused] == [step]


def test_an_update_branch_starts_a_new_run_and_is_kept() -> None:
    result = _plan(_stale("update_branch", run_messages=[DRAFT_END]))
    assert [a.step for a in result.plan] == ["update_branch"]
    assert result.refused == ()


def test_the_retarget_of_the_same_pr_is_kept() -> None:
    result = _plan(
        _stale(run_messages=[DRAFT_END]),
        retarget=[{"short": PR, "step": "retarget", "head": HEAD}],
    )
    assert [a.step for a in result.plan] == ["retarget"]


def test_a_refused_run_spends_none_of_the_cap_and_is_not_deferred() -> None:
    other = _stale("rerun", short="omnimarket#9390")
    result = _plan(_stale(run_messages=[DRAFT_END]), other, class_cap=4)
    assert [a.short for a in result.plan] == ["omnimarket#9390"]
    assert result.deferred == ()
    spent = _plan(_stale(run_messages=[DRAFT_END]), class_cap=0, class_reads=0)
    assert spent.deferred == ()
    assert [a.run_id for a in spent.refused] == [RUN]


def test_the_refused_run_is_remembered_so_it_is_not_offered_again() -> None:
    result = _plan(_stale(run_messages=[DRAFT_END]))
    assert result.stale_memory[PR].heads == {HEAD: (f"rerun_run:{RUN}",)}


def test_the_words_match_what_the_refusal_step_of_the_workflows_prints() -> None:
    """A reworded refusal step would let the restart back in; this fails first."""
    printed = [
        line.split("::error::", 1)[1].rstrip('"')
        for path in sorted(WORKFLOWS.glob("*.yml"))
        for line in path.read_text().splitlines()
        if 'echo "::error::' in line and "draft. Mark it ready" in line
    ]
    assert printed
    for message in printed:
        assert _plan(_stale(run_messages=[message])).plan == (), message
