# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21146 AC5 -- the close path reads PR facts through the GitHub gateway node.

The ticket node's Done write runs ``node_dod_verify`` where there is no GitHub
login, so every read of a PR there must go to
``node_github_repo_gateway_effect``. Each GitHub lookup of the verify runs here
with a ``gh`` on PATH that records the call and fails, a local source that holds
nothing and a recorded gateway.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_dod_verify.handlers import (
    handler_dod_evidence_github_effect as hd_mod,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_evidence_github_lookup import (
    EnumDodEvidenceGithubOperation as Lookup,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_evidence_github_lookup import (
    ModelDodEvidenceGithubLookupCommand,
)
from tests.unit.nodes.node_dod_verify.conftest import EmptyLocalSource

pytestmark = pytest.mark.unit

_REPO = "OmniNode-ai/omnimarket"
_TICKET = "OMN-27776"
_HEAD = "a" * 40
_MERGE = "b" * 40
_PARENT = "c" * 40


class _LocalSource(EmptyLocalSource):
    def cwd_repo(self, cwd: object = None) -> str | None:
        return _REPO

    def contract_repositories(self, ticket_id: str) -> list[str] | None:
        return [_REPO]

    def pr_head_facts(self, repo: str, number: int) -> dict[str, Any] | None:
        return None

    def head_check_run(
        self, repo: str, number: int, head_sha: str, name: str
    ) -> tuple[str, dict[str, Any] | None]:
        return "unknown", None


class _RecordedGateway:
    """Answers every read of the close path and records its operation."""

    def __init__(self) -> None:
        self.operations: list[str] = []

    def read(self, request: Any) -> Any:
        from omnimarket.models import model_github_gateway_io as io

        op = request.operation.value
        self.operations.append(op)
        repo = request.repo
        if op == "merged_pr":
            return io.ModelMergedPrResult(
                repo=repo,
                pr_number=request.pr_number,
                state="MERGED",
                merged=True,
                head_sha=_HEAD,
                head_ref="omn-27776-fix",
                base_ref="dev",
                merge_commit_sha=_MERGE,
                merged_at="2026-12-24T10:00:00Z",
            )
        if op == "merged_pr_search":
            return io.ModelMergedPrSearchResult(
                repo=repo,
                ticket_id=request.ticket_id,
                truncated=False,
                prs=[
                    io.ModelMergedPrCandidate(
                        number=7, title=f"fix({_TICKET}): x", head_ref="x"
                    )
                ],
            )
        if op == "pr_head_facts":
            return io.ModelPrHeadFactsResult(
                repo=repo,
                pr_number=request.pr_number,
                head_sha=_HEAD,
                author="a-bot",
                labels=["l"],
                title="t",
            )
        if op == "pr_files":
            return io.ModelPrFilesResult(
                repo=repo,
                pr_number=request.pr_number,
                truncated=False,
                files=[io.ModelPrFile(filename="a.py", status="modified")],
            )
        if op == "commit_parents":
            return io.ModelCommitParentsResult(
                repo=repo, head_sha=request.head_sha, parents=[_PARENT]
            )
        if op == "required_contexts":
            return io.ModelRequiredContextsResult(
                repo=repo,
                branch=request.branch,
                classic_contexts=["CI Summary"],
                rule_contexts=[],
            )
        if op == "commit_check_rollup":
            return io.ModelCommitCheckRollupResult(
                repo=repo,
                head_sha=request.head_sha,
                truncated=False,
                check_suites=[
                    io.ModelCheckSuiteBranch(id=1, head_branch="omn-27776-fix")
                ],
                check_runs=[
                    io.ModelRollupCheckRun(
                        id=2,
                        name="CI Summary",
                        status="completed",
                        conclusion="success",
                        suite_id=1,
                    )
                ],
            )
        if op == "commit_check_runs":
            return io.ModelCommitCheckRunsResult(
                repo=repo,
                head_sha=request.head_sha,
                truncated=False,
                check_runs=[
                    io.ModelCheckRun(
                        id=3, name="gate", status="completed", conclusion="failure"
                    )
                ],
            )
        if op == "check_run_annotations":
            return io.ModelCheckRunAnnotationsResult(
                repo=repo,
                check_run_id=request.check_run_id,
                truncated=False,
                messages=["why"],
            )
        raise AssertionError(f"unexpected gateway operation {op}")


@pytest.fixture
def gh_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "gh-calls.log"
    stub = tmp_path / "bin" / "gh"
    stub.parent.mkdir()
    stub.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexit 1\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{os.environ['PATH']}")
    return log


_CASES = {
    "pr_for_ticket": (
        Lookup.LOOKUP_PR_FOR_TICKET,
        {"ticket_id": _TICKET, "repo": _REPO},
    ),
    "repo_for_ticket": (Lookup.LOOKUP_REPO_FOR_TICKET, {"ticket_id": _TICKET}),
    "merge_state": (Lookup.FETCH_PR_MERGE_STATE, {"repo": _REPO, "pr_number": 7}),
    "checks_green": (Lookup.FETCH_PR_CHECKS_GREEN, {"repo": _REPO, "pr_number": 7}),
    "diff_facts": (Lookup.FETCH_PR_DIFF_FACTS, {"repo": _REPO, "pr_number": 7}),
    "contract_repo_merged_prs": (
        Lookup.LIST_CONTRACT_REPO_MERGED_PRS,
        {"ticket_id": _TICKET},
    ),
    "head_facts": (Lookup.FETCH_PR_HEAD_FACTS, {"repo": _REPO, "pr_number": 7}),
    "head_check_run": (
        Lookup.FETCH_HEAD_CHECK_RUN,
        {"repo": _REPO, "pr_number": 7, "head_sha": _HEAD, "check_name": "gate"},
    ),
}


def _run(case: str, gateway: Any) -> Any:
    operation, fields = _CASES[case]
    handler = hd_mod.HandlerDodEvidenceGithubEffect(
        local_source=_LocalSource(),
        gateway=gateway,
    )
    return handler.handle(
        ModelDodEvidenceGithubLookupCommand(operation=operation, **fields)
    ).events[0]


@pytest.mark.parametrize("case", sorted(_CASES))
def test_close_path_lookup_reads_the_gateway_and_starts_no_gh(
    case: str, gh_log: Path
) -> None:
    gateway = _RecordedGateway()

    event = _run(case, gateway)

    assert not gh_log.exists(), gh_log.read_text()
    assert gateway.operations, case
    assert event.resolved
    assert not event.error_code


def test_close_path_answers_are_the_gateways(gh_log: Path) -> None:
    gateway = _RecordedGateway()

    assert _run("pr_for_ticket", gateway).text_value == "7"
    assert _run("repo_for_ticket", gateway).text_value == _REPO
    assert _run("merge_state", gateway).merged is True
    assert _run("checks_green", gateway).checks_green is True
    diff = _run("diff_facts", gateway).diff_facts
    assert (diff.parent_commit_sha, diff.changed_files[0].path) == (_PARENT, "a.py")
    assert _run("contract_repo_merged_prs", gateway).merged_prs[0].head_sha == _HEAD
    assert _run("head_facts", gateway).pr_head_facts.author == "a-bot"
    assert _run("head_check_run", gateway).check_run["annotations"] == [
        {"message": "why"}
    ]
    assert not gh_log.exists(), gh_log.read_text()
