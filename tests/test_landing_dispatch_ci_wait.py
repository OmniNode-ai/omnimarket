# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A red head whose only red is a draft run's summary waits while any check at the head runs (OMN-27211).

Marking a draft ready starts a new run of the CI workflow at the same head, and the draft run's ``CI Summary`` stays red
until the new run posts its own. The watcher names each run's workflow, so a later run of the summary's own workflow
marks that red as the draft run's, and then any check queued or running holds it, whichever workflow posted the check.
The landing controller asks ``list_pending_required`` and sends no fix worker while it names the summary.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_list_pending_required import (
    HandlerListPendingRequired,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_pending_required_facts import (
    ModelPendingRequiredFacts,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_watcher_ci import (
    ModelWatcherCi,
)

HEAD = "a" * 40
DRAFT_RUN = "52099481096"
READY_RUN = "52187761829"
SUMMARY = "CI Summary"
RED_AT = "2026-10-05T14:40:00Z"
NOW = "2026-10-05T15:00:00Z"
OTHER_RUN = "52187761900"


def _held(
    going: list[str],
    red: tuple[str, ...] = (SUMMARY,),
    required: tuple[str, ...] | None = (SUMMARY, "lint"),
    run: str = READY_RUN,
    status: str = "in_progress",
    workflows: dict[str, str] | None = None,
) -> tuple[str, ...]:
    """What the controller is told about a head whose ``red`` ended in the draft run while ``going`` run in ``run``."""
    named = {DRAFT_RUN: "CI", run: "CI"} if workflows is None else workflows
    ci = ModelWatcherCi(
        sha=HEAD,
        red=red,
        pending=tuple(going),
        runs=(
            *((n, "completed", "failure", RED_AT) for n in red),
            *((n, status, "", "") for n in going),
        ),
        last_red_completed_at=RED_AT,
        red_facts=tuple((n, "failure", DRAFT_RUN, RED_AT) for n in red),
        pending_facts=tuple((n, run) for n in going),
        run_workflows=tuple(named.items()),
    )
    request = ModelPendingRequiredFacts(ci=ci, head=HEAD, required=required, now=NOW)
    return HandlerListPendingRequired().handle(request).pending


@pytest.mark.parametrize("status", ["queued", "in_progress"])
@pytest.mark.parametrize(
    "going",
    [
        ["Repo Scripts Tests", "Repo Scripts K8s Tests"],
        ["Repo Scripts DB Tests"],
    ],
)
def test_draft_time_summary_waits_for_the_repository_script_jobs_alone(
    going: list[str], status: str
) -> None:
    assert SUMMARY in _held(going, status=status)


@pytest.mark.parametrize(
    "gate",
    [
        "typecheck",
        "Coverage Sweep Gate",
        "contract-topic-graph",
        "hardcoded-model-config",
        "Canonical File Shape (OMN-20304)",
    ],
)
def test_draft_time_summary_waits_for_one_job_of_the_newer_run(gate: str) -> None:
    assert SUMMARY in _held([gate])


@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_draft_time_summary_waits_for_another_workflows_check(status: str) -> None:
    named = {DRAFT_RUN: "CI", READY_RUN: "CI", OTHER_RUN: "CodeQL"}
    held = _held(["Analyze (python)"], run=OTHER_RUN, status=status, workflows=named)
    assert SUMMARY in held


@pytest.mark.parametrize("going", ["contract-topic-graph", "Tests (Split 1/12)"])
def test_draft_time_rule_needs_a_newer_run_of_the_summarys_workflow(going: str) -> None:
    named = {DRAFT_RUN: "CI", OTHER_RUN: "Contract topic graph"}
    assert SUMMARY not in _held([going], run=OTHER_RUN, workflows=named)


@pytest.mark.parametrize("required", [(SUMMARY, "typecheck"), None])
def test_draft_time_summary_beside_a_real_red_is_not_held(
    required: tuple[str, ...] | None,
) -> None:
    held = _held(["Repo Scripts Tests"], red=(SUMMARY, "typecheck"), required=required)
    assert SUMMARY not in held


def test_draft_time_rule_never_holds_the_only_runs_red_summary() -> None:
    assert SUMMARY not in _held(["Repo Scripts Tests"], run=DRAFT_RUN)


@pytest.mark.parametrize(
    "workflows", [{}, {DRAFT_RUN: "CI", READY_RUN: ""}, {READY_RUN: "CI"}]
)
def test_draft_time_rule_takes_the_pattern_while_a_workflow_name_is_unread(
    workflows: dict[str, str],
) -> None:
    assert SUMMARY in _held(["Tests (Split 1/12)"], workflows=workflows)
    assert SUMMARY not in _held(["Analyze (python)"], workflows=workflows)
