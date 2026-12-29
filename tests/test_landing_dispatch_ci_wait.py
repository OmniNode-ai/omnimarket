# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A red head whose only red is a draft run's summary waits for the newer run (OMN-27211).

A CI summary that lists every job in ``needs`` has no check-run in the newer run until those jobs end, so the draft
run's summary stays red while any one of them is queued or running: a test split, a repository script test job, or a
single gate. The landing controller asks ``list_pending_required`` and sends no fix worker while it names the summary.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_list_pending_required import (
    HandlerListPendingRequired,
    load_pending_required_policy,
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
WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
# Jobs of this repository's ci.yml whose name a separate workflow of another repository also uses, where a later run
# of that workflow must not stand for a newer CI run.
NAMED_ELSEWHERE = {
    "Canonical File Shape (OMN-20304)",
    "contract-topic-graph",
    "hardcoded-model-config",
}


def _held(
    going: list[str],
    red: tuple[str, ...] = (SUMMARY,),
    required: tuple[str, ...] | None = (SUMMARY, "lint"),
    run: str = READY_RUN,
    status: str = "in_progress",
) -> tuple[str, ...]:
    """What the controller is told about a head whose ``red`` ended in the draft run while ``going`` run in ``run``."""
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
        "Short Checks",
        "Coverage Sweep Gate",
        "Release Staleness (OMN-18010)",
        "Python Quality",
        "CRLF Gate",
        "Tenant RLS Isolation",
        "Smart Test Selection",
    ],
)
def test_draft_time_summary_waits_for_one_gate_left_running(gate: str) -> None:
    assert SUMMARY in _held([gate])


@pytest.mark.parametrize("required", [(SUMMARY, "typecheck"), None])
def test_draft_time_summary_beside_a_real_red_is_not_held(
    required: tuple[str, ...] | None,
) -> None:
    held = _held(["Repo Scripts Tests"], red=(SUMMARY, "typecheck"), required=required)
    assert SUMMARY not in held


def test_draft_time_rule_never_holds_the_only_runs_red_summary() -> None:
    assert SUMMARY not in _held(["Repo Scripts Tests"], run=DRAFT_RUN)


@pytest.mark.parametrize(
    "other",
    [
        "Analyze (python)",
        "CodeQL",
        "Repo Evidence Dependency",
        "detect-changes",
        "contract-topic-graph",
        "Canonical File Shape (OMN-20304)",
    ],
)
def test_draft_time_rule_takes_no_other_workflows_check_as_the_newer_run(
    other: str,
) -> None:
    assert SUMMARY not in _held([other])


def test_draft_time_summary_covers_every_job_only_this_ci_workflow_names() -> None:
    """A job added to ci.yml and left out of the contract would send a worker while it alone runs."""
    used: dict[str, set[str]] = {}
    for path in WORKFLOWS.glob("*.yml"):
        doc = yaml.safe_load(path.read_text())
        if "pull_request" not in str(doc.get(True) or doc.get("on")):
            continue
        for key, job in doc["jobs"].items():
            used.setdefault(str(job.get("name", key)), set()).add(path.name)
    pattern = load_pending_required_policy().summed_checks[SUMMARY]
    missing = [
        name
        for name, files in used.items()
        if files == {"ci.yml"}
        and name not in {SUMMARY, *NAMED_ELSEWHERE}
        # a matrix job's check-run carries the values where the file has the expression
        and not re.search(pattern, name.replace("${{ matrix.split }}", "1"))
    ]
    assert missing == []
