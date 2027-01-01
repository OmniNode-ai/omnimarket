# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check name alone is not proof of a particular run or attempt."""

import pytest

from omnimarket.models.model_github_gateway_io import (
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelRunJob,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    exact_job,
    latest_check,
)

pytestmark = pytest.mark.unit


def test_newer_success_supersedes_a_red_with_the_same_name() -> None:
    red = ModelCheckRun(
        id=1,
        name="unit",
        status="completed",
        conclusion="failure",
        started_at="2026-12-30T10:00:00Z",
    )
    green = red.model_copy(update={"id": 2, "conclusion": "success"})
    page = ModelCommitCheckRunsResult(
        repo="org/project",
        head_sha="a" * 40,
        truncated=False,
        check_runs=[green, red],
    )
    with pytest.raises(ValueError, match="no_finished_failure"):
        latest_check(page, page.head_sha, red.name)


def test_job_must_match_the_check_id_and_latest_attempt() -> None:
    head = "a" * 40
    run = ModelWorkflowRunSummary(
        id=121,
        name="CI",
        workflow_id=94,
        head_sha=head,
        event="pull_request",
        run_number=1,
        run_attempt=2,
        created_at="2026-12-30T10:00:00Z",
        updated_at="2026-12-30T10:05:00Z",
        html_url="https://example.org/run",
    )
    workflows = ModelWorkflowRunsResult(repo="org/project", truncated=False, runs=[run])
    job = ModelRunJob(
        id=11,
        name="unit",
        status="completed",
        conclusion="failure",
        run_attempt=2,
    )
    check = ModelCheckRun(
        id=job.id, name=job.name, status="completed", conclusion="failure"
    )
    page = ModelRunJobsResult(
        repo=workflows.repo, run_id=run.id, truncated=False, jobs=[job]
    )
    assert exact_job(head, check, workflows, [page]) == (run, job)
    previous = job.model_copy(update={"run_attempt": 1})
    with pytest.raises(ValueError, match="job_disagrees"):
        exact_job(
            head, check, workflows, [page.model_copy(update={"jobs": [previous]})]
        )
    with pytest.raises(ValueError, match="ambiguous_or_missing_job"):
        exact_job(head, check.model_copy(update={"id": 12}), workflows, [page])
