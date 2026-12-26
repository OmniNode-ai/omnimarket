# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the lint steps of ``.github/workflows/ci.yml`` wherever they run (OMN-24562).

The required ``lint`` context is an aggregate job that waits for parallel group jobs named
``lint-group-<n>``. A test that asks "is this gate step wired into lint" reads every step of every
group job through :func:`lint_steps`, so splitting or moving steps between groups does not change
what it asserts. The aggregate's own steps are included.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

LINT_AGGREGATE = "lint"
LINT_GROUP_PREFIX = "lint-group-"
SHORT_CHECKS = "short-checks"


def lint_group_ids(jobs: Mapping[str, Any]) -> list[str]:
    """The ids of the parallel lint group jobs, in numeric order."""
    ids = [name for name in jobs if name.startswith(LINT_GROUP_PREFIX)]
    return sorted(ids, key=lambda name: int(name[len(LINT_GROUP_PREFIX) :]))


def lint_jobs(workflow: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The aggregate ``lint`` job followed by every group job."""
    jobs = workflow["jobs"]
    return [jobs[LINT_AGGREGATE], *(jobs[name] for name in lint_group_ids(jobs))]


def lint_steps(workflow: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every step of the lint aggregate and its group jobs."""
    return [step for job in lint_jobs(workflow) for step in job.get("steps", [])]


def lint_job_with_step(
    workflow: Mapping[str, Any], step_name: str
) -> dict[str, Any] | None:
    """The lint job (group or aggregate) that carries the step named ``step_name``."""
    for job in lint_jobs(workflow):
        if any(step.get("name") == step_name for step in job.get("steps", [])):
            return job
    return None


def job_with_lint_steps(workflow: Mapping[str, Any], job_id: str) -> dict[str, Any]:
    """The job, or the check of the Short Checks job; for ``lint`` the aggregate carrying every group's steps."""
    if job_id != LINT_AGGREGATE:
        return check_job(workflow, job_id)
    job: dict[str, Any] = workflow["jobs"][job_id]
    return {**job, "steps": lint_steps(workflow)}


def check_job(workflow: Mapping[str, Any], check_id: str) -> dict[str, Any]:
    """The check ``check_id`` as a job, whether it runs as one or as a step (OMN-26822).

    The Short Checks job runs each short check as one step that carries the id and the name
    of the job it was. The answer has that name, the conditions of the job that runs it, and
    the one step.
    """
    jobs = workflow["jobs"]
    if check_id in jobs:
        job: dict[str, Any] = jobs[check_id]
        return job
    shared = jobs[SHORT_CHECKS]
    step = next(s for s in shared["steps"] if s.get("id") == check_id)
    kept = {k: v for k, v in shared.items() if k in ("if", "needs", "runs-on")}
    return {**kept, "name": step["name"], "steps": [step]}
