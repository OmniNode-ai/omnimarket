# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A GitHub gateway that answers from fixtures recorded as ``gh`` calls.

The handler's PR reads go to ``node_github_repo_gateway_effect`` and start no
``gh`` process (OMN-21146). The fixtures of these tests predate that: each is
GitHub's answer keyed by the ``gh`` call that once read it. This double turns a
typed gateway request into that key, asks the test's patched ``subprocess.run``
and returns the gateway's typed result, so the verdict logic is still driven by
the same recorded answers. No process is started when the fixture is patched,
and an unpatched ``gh`` is never run.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from omnimarket.handlers.scm.handler_gateway_read_client import GatewayReadError
from omnimarket.nodes.node_github_repo_gateway_effect.models import (
    model_gateway_io as io,
)

_REAL_RUN = subprocess.run


def _ask(*argv: str) -> str:
    if subprocess.run is _REAL_RUN:
        raise GatewayReadError("no recorded GitHub answer in this test")
    try:
        done = subprocess.run(
            ["gh", *argv], capture_output=True, text=True, timeout=30, check=False
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise GatewayReadError(f"gh invocation failed: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or "").strip()
        raise GatewayReadError(detail or f"non-zero exit ({done.returncode})")
    return done.stdout or ""


def _value(*argv: str) -> Any:
    out = _ask(*argv)
    try:
        return json.loads(out or "null")
    except json.JSONDecodeError as exc:
        raise GatewayReadError("unparseable JSON") from exc


def _lines(*argv: str) -> list[dict[str, Any]]:
    try:
        return [json.loads(line) for line in _ask(*argv).splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise GatewayReadError("unparseable JSON") from exc


class GhFixtureGateway:
    """``read(request) -> result`` over the test's recorded ``gh`` answers."""

    def __init__(self) -> None:
        self._heads: dict[tuple[str, int], str] = {}

    def read(self, request: io.ModelGithubGatewayRequest) -> io.GithubGatewayResult:
        op, repo = request.operation, request.repo
        operations = io.EnumGithubGatewayOperation
        if op is operations.MERGED_PR:
            return self._merged_pr(repo, int(request.pr_number or 0))
        if op is operations.MERGED_PR_SEARCH:
            rows = _value(
                "pr", "list", "--repo", repo, "--search", str(request.ticket_id)
            )
            for row in rows or []:
                if row.get("headRefName"):
                    self._heads[(repo, row["number"])] = row["headRefName"]
            return io.ModelMergedPrSearchResult(
                repo=repo,
                ticket_id=str(request.ticket_id),
                truncated=False,
                prs=[
                    io.ModelMergedPrHit(number=row["number"], title=row["title"])
                    for row in rows or []
                ],
            )
        if op is operations.REQUIRED_CHECKS:
            return self._required_checks(repo, str(request.branch))
        if op is operations.COMMIT_CHECK_RUNS:
            return self._check_runs(repo, str(request.head_sha))
        raise GatewayReadError(f"no recorded answer for {op.value}")

    def _merged_pr(self, repo: str, number: int) -> io.ModelMergedPrResult:
        if head_ref := self._heads.get((repo, number)):
            return io.ModelMergedPrResult(
                repo=repo,
                pr_number=number,
                state="MERGED",
                merged=True,
                head_sha="",
                head_ref=head_ref,
                base_ref="",
            )
        data = _value(
            "pr",
            "view",
            str(number),
            "--repo",
            repo,
            "--json",
            "headRefName,baseRefName,headRefOid,state,mergedAt,mergeCommit",
        )
        if not isinstance(data, dict):
            raise GatewayReadError("the recorded PR view is not an object")
        commit = data.get("mergeCommit")
        return io.ModelMergedPrResult(
            repo=repo,
            pr_number=number,
            state=str(data.get("state") or "UNKNOWN"),
            merged=bool(data.get("mergedAt")),
            head_sha=str(data.get("headRefOid") or ""),
            head_ref=str(data.get("headRefName") or ""),
            base_ref=str(data.get("baseRefName") or ""),
            merge_commit_sha=commit.get("oid") if isinstance(commit, dict) else None,
            merged_at=data.get("mergedAt"),
        )

    @staticmethod
    def _required_checks(repo: str, branch: str) -> io.ModelRequiredChecksResult:
        def probe(endpoint: str, *, rules: bool) -> io.ModelRequiredChecksProbe:
            try:
                data = _value("api", f"repos/{repo}/{endpoint}")
            except GatewayReadError as exc:
                return io.ModelRequiredChecksProbe(detail=str(exc))
            if rules:
                names = [
                    check["context"]
                    for rule in data or []
                    if rule.get("type") == "required_status_checks"
                    for check in rule["parameters"]["required_status_checks"]
                ]
            elif isinstance(data, list):
                names = list(data)
            else:
                data = data or {}
                names = list(data.get("contexts", [])) + [
                    check["context"] for check in data.get("checks", [])
                ]
            return io.ModelRequiredChecksProbe(contexts=sorted(set(names)))

        return io.ModelRequiredChecksResult(
            repo=repo,
            branch=branch,
            classic=probe(
                f"branches/{branch}/protection/required_status_checks", rules=False
            ),
            rules=probe(f"rules/branches/{branch}", rules=True),
        )

    @staticmethod
    def _check_runs(repo: str, sha: str) -> io.ModelCommitCheckRunsResult:
        rows = _lines("api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
        branches: dict[int, str | None] = {}
        if any(row.get("check_suite") for row in rows):
            branches = {
                suite["id"]: suite.get("head_branch")
                for suite in _lines(
                    "api", f"repos/{repo}/commits/{sha}/check-suites?per_page=100"
                )
            }
        return io.ModelCommitCheckRunsResult(
            repo=repo,
            head_sha=sha,
            truncated=False,
            check_runs=[
                io.ModelCheckRun(
                    id=int(row.get("id") or index),
                    name=str(row["name"]),
                    status=str(row.get("status") or ""),
                    conclusion=row.get("conclusion"),
                    completed_at=row.get("completed_at"),
                    head_branch=branches.get((row.get("check_suite") or {}).get("id")),
                )
                for index, row in enumerate(rows, start=1)
            ],
        )
