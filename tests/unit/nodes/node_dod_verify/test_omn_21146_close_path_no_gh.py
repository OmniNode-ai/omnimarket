# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-21146 AC5 -- the close path of the ticket node starts no ``gh`` process.

Closing a ticket runs ``node_dod_verify`` from the ticket node's own process,
which holds no GitHub login. Every pull request read the local source does not
answer goes to the GitHub gateway node. A ``gh`` on PATH here fails on any call
and records it, and each read of the handler is driven with an empty local
source.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.nodes.node_dod_verify.handlers import (
    handler_dod_evidence_github_effect as hd_mod,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_evidence_github_lookup import (
    EnumDodEvidenceGithubOperation as Op,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_evidence_github_lookup import (
    ModelDodEvidenceGithubLookupCommand,
    ModelDodEvidenceGithubLookupResultEvent,
)
from omnimarket.nodes.node_github_repo_gateway_effect.models import (
    model_gateway_io as io,
)
from tests.unit.nodes.node_dod_verify.conftest import EmptyLocalSource

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnimarket"
_TICKET = "OMN-90501"
_HEAD = "a" * 40
_MERGE = "b" * 40
_PARENT = "c" * 40


class _CwdSource(EmptyLocalSource):
    def cwd_repo(self, cwd: object = None) -> str | None:
        return _REPO


class _Gateway:
    """Answers each gateway read the handler sends and records its operation."""

    def __init__(self) -> None:
        self.operations: list[str] = []
        self.conclusion = "success"

    def read(self, request: io.ModelGithubGatewayRequest) -> io.GithubGatewayResult:
        op = request.operation
        self.operations.append(op.value)
        repo = request.repo
        if op is io.EnumGithubGatewayOperation.MERGED_PR_SEARCH:
            assert request.ticket_id is not None
            return io.ModelMergedPrSearchResult(
                repo=repo,
                ticket_id=request.ticket_id,
                truncated=False,
                prs=[io.ModelMergedPrHit(number=7, title=f"fix({_TICKET}): x")],
            )
        if op is io.EnumGithubGatewayOperation.MERGED_PR:
            return io.ModelMergedPrResult(
                repo=repo,
                pr_number=7,
                state="MERGED",
                merged=True,
                head_sha=_HEAD,
                head_ref="topic",
                base_ref="dev",
                merge_commit_sha=_MERGE,
                merged_at="2026-10-10T00:00:00Z",
            )
        if op is io.EnumGithubGatewayOperation.PR_TEXT:
            assert request.include_output
            return io.ModelPrTextResult(
                repo=repo,
                pr_number=7,
                title="t",
                body="",
                body_truncated=False,
                state="closed",
                is_draft=False,
                merged=True,
                author="dev",
                head_ref="topic",
                head_sha=_HEAD,
                base_ref="dev",
                truncated=False,
                labels=["one"],
            )
        if op is io.EnumGithubGatewayOperation.COMMIT_CHECK_RUNS:
            assert request.head_sha is not None
            run = io.ModelCheckRun(
                id=11,
                name="CI Summary",
                status="completed",
                conclusion=self.conclusion,
                head_branch="topic",
                completed_at="2026-10-10T00:00:00Z",
            )
            return io.ModelCommitCheckRunsResult(
                repo=repo,
                head_sha=request.head_sha,
                truncated=False,
                check_runs=[run],
            )
        if op is io.EnumGithubGatewayOperation.CHECK_RUN_ANNOTATIONS:
            assert request.job_id == 11
            return io.ModelCheckRunAnnotationsResult(
                repo=repo, job_id=11, truncated=False, messages=["why"]
            )
        if op is io.EnumGithubGatewayOperation.COMMIT_PARENTS:
            assert request.head_sha == _MERGE
            return io.ModelCommitParentsResult(
                repo=repo, head_sha=_MERGE, parents=[_PARENT]
            )
        if op is io.EnumGithubGatewayOperation.PR_FILES:
            return io.ModelPrFilesResult(
                repo=repo,
                pr_number=7,
                truncated=False,
                files=[io.ModelPrFile(filename="a.py", status="added")],
            )
        if op is io.EnumGithubGatewayOperation.REQUIRED_CHECKS:
            assert request.branch == "dev"
            return io.ModelRequiredChecksResult(
                repo=repo,
                branch="dev",
                classic=io.ModelRequiredChecksProbe(contexts=["CI Summary"]),
                rules=io.ModelRequiredChecksProbe(contexts=[]),
            )
        raise AssertionError(f"unexpected gateway read: {op.value}")


@pytest.fixture
def gh_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "gh-calls.log"
    stub = tmp_path / "gh"
    stub.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 1\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return log


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    fake = _Gateway()
    monkeypatch.setattr(hd_mod, "_default_local_source", _CwdSource)
    # ``raising=False``: the merge base of the test has no such seam, and there
    # the gh stub is what records the reads.
    monkeypatch.setattr(hd_mod, "_default_gateway_client", lambda: fake, raising=False)
    return fake


def _run(operation: Op, **fields: object) -> ModelDodEvidenceGithubLookupResultEvent:
    command = ModelDodEvidenceGithubLookupCommand.model_validate(
        {"correlation_id": uuid4(), "operation": operation, **fields}
    )
    event = hd_mod.HandlerDodEvidenceGithubEffect().handle(command).events[0]
    assert isinstance(event, ModelDodEvidenceGithubLookupResultEvent)
    return event


def test_every_pr_read_of_the_close_path_goes_to_the_gateway_with_no_gh(
    gh_calls: Path, gateway: _Gateway
) -> None:
    pr = {"repo": _REPO, "pr_number": 7}
    # Every read runs before any assertion, so a ``gh`` call is what fails first.
    by_ticket = _run(Op.LOOKUP_PR_FOR_TICKET, repo=_REPO, ticket_id=_TICKET)
    by_repo = _run(Op.LOOKUP_REPO_FOR_TICKET, ticket_id=_TICKET)
    merge_state = _run(Op.FETCH_PR_MERGE_STATE, **pr)
    facts = _run(Op.FETCH_PR_HEAD_FACTS, **pr).pr_head_facts
    diff = _run(Op.FETCH_PR_DIFF_FACTS, **pr).diff_facts
    green = _run(Op.FETCH_PR_CHECKS_GREEN, **pr)
    gateway.conclusion = "failure"
    check = _run(
        Op.FETCH_HEAD_CHECK_RUN, head_sha=_HEAD, check_name="CI Summary", **pr
    ).check_run

    assert not gh_calls.exists(), gh_calls.read_text()
    assert (by_ticket.text_value, by_repo.text_value) == ("7", _REPO)
    assert merge_state.merged is True
    assert facts is not None
    assert (facts.head_sha, facts.labels) == (_HEAD, ("one",))
    assert diff is not None
    assert (diff.parent_commit_sha, [f.path for f in diff.changed_files]) == (
        _PARENT,
        ["a.py"],
    )
    assert "all 1 required context(s) green" in (green.detail or ""), green.detail
    assert check is not None
    assert check["annotations"] == [{"message": "why"}]
    assert set(gateway.operations) == {
        "merged_pr_search",
        "merged_pr",
        "pr_text",
        "commit_parents",
        "pr_files",
        "required_checks",
        "commit_check_runs",
        "check_run_annotations",
    }
