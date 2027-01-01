# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The source request must remain scoped even on a partial read."""

import pytest

from omnimarket.models.model_github_gateway_io import (
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    GatewayReads,
)

pytestmark = pytest.mark.unit


class _Capture:
    def __init__(self) -> None:
        self.requests: list[ModelGithubGatewayRequest] = []

    def read(self, request: ModelGithubGatewayRequest) -> ModelMergedPrResult:
        self.requests.append(request)
        return ModelMergedPrResult(
            repo="org/other",
            pr_number=9,
            state="OPEN",
            merged=False,
            head_sha="a" * 40,
            head_ref="branch",
            base_ref="main",
        )


def test_gateway_read_binds_repo_and_disables_commit_payload() -> None:
    port = _Capture()
    with pytest.raises(ValueError, match="wrong_gateway_repo"):
        GatewayReads(port, "org/project", 9).head()
    assert len(port.requests) == 1
    assert not port.requests[0].include_commits


def test_no_unscoped_history_or_log_read() -> None:
    port = _Capture()
    reader = GatewayReads(port, "org/project", 9)
    head = "a" * 40
    for call in (
        reader.facts,
        lambda: reader.checks(head),
        lambda: reader.statuses(head),
        lambda: reader.runs(head),
        lambda: reader.jobs(19),
    ):
        with pytest.raises(ValueError, match="unexpected_gateway_reply"):
            call()
    facts, checks, statuses, runs, jobs = port.requests
    assert all(req.repo == "org/project" for req in port.requests)
    assert facts.operation.value == "open_pr_facts"
    assert checks.head_sha == statuses.head_sha == runs.head_sha == head
    assert statuses.operation.value == "commit_statuses"
    assert not checks.include_output
    assert jobs.run_id == 19
