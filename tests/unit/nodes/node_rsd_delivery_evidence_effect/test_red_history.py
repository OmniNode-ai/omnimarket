# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Distinct failed contexts in a single workflow share a single observed job page."""

from datetime import UTC, datetime

import pytest

from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation as Op,
)
from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelGithubGatewayRequest,
    ModelRunJob,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    GatewayReads,
    read_history,
    read_once,
)

pytestmark = pytest.mark.unit
_HEAD = "a" * 40
_NOW = datetime(2026, 12, 30, tzinfo=UTC)


class _History:
    def __init__(self, *, refuse: bool = False) -> None:
        self.refuse = refuse
        self.calls: list[Op] = []

    def read(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        self.calls.append(request.operation)
        jobs = [
            ModelRunJob(
                id=i, name=name, status="completed", conclusion="failure", run_attempt=2
            )
            for i, name in [(41, "alpha"), (42, "beta")]
        ]
        if request.operation == Op.COMMIT_CHECK_RUNS:
            return ModelCommitCheckRunsResult(
                repo=request.repo,
                head_sha=_HEAD,
                truncated=False,
                check_runs=[
                    ModelCheckRun(
                        id=j.id,
                        name=j.name,
                        status=j.status,
                        conclusion=j.conclusion,
                        started_at=_NOW.isoformat(),
                    )
                    for j in jobs
                ],
            )
        if request.operation == Op.WORKFLOW_RUNS:
            run = ModelWorkflowRunSummary(
                id=81,
                name="ci",
                workflow_id=90,
                head_sha=_HEAD,
                event="pull_request",
                run_number=1,
                run_attempt=2,
                created_at=_NOW.isoformat(),
                updated_at=_NOW.isoformat(),
                html_url="https://example.org",
            )
            return ModelWorkflowRunsResult(
                repo=request.repo,
                truncated=False,
                runs=[run, run.model_copy(update={"head_sha": "c" * 40, "id": 82})],
            )
        if self.refuse:
            raise TimeoutError("read failed")
        return ModelRunJobsResult(
            repo=request.repo, run_id=81, jobs=jobs, truncated=False
        )


def test_two_names_share_one_read_and_no_other_head_is_asked() -> None:
    port = _History()
    gateway = GatewayReads(port, "org/project", 6)
    page = read_once(lambda: _NOW, lambda: gateway.checks(_HEAD))
    history = read_history(gateway, _HEAD, lambda: _NOW, page)
    assert history.locate("beta")[1].id == 42
    assert history.locate("alpha")[1].id == 41
    assert port.calls == [Op.COMMIT_CHECK_RUNS, Op.WORKFLOW_RUNS, Op.RUN_JOBS]


def test_refusal_cannot_be_mistaken_for_an_empty_page() -> None:
    port = _History(refuse=True)
    gateway = GatewayReads(port, "org/project", 6)
    page = read_once(lambda: _NOW, lambda: gateway.checks(_HEAD))
    history = read_history(gateway, _HEAD, lambda: _NOW, page)
    assert history.pages[0].error == "TimeoutError"
    with pytest.raises(ValueError, match="jobs_unread"):
        history.locate("beta")
