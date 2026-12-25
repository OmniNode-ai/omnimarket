# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A gateway that answers from a test's faked ``subprocess.run`` (OMN-21146).

The handler reads GitHub through ``node_github_repo_gateway_effect``. The
fixtures of the older suites describe each read as the ``gh`` command it replaced,
by patching ``subprocess.run``. This gateway builds that command from the typed
request, runs it through the patched function and returns the typed result, so
those fixtures keep saying what GitHub answers. With ``subprocess.run`` not
patched it refuses: no test here starts a real ``gh``.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

from omnimarket.handlers.scm.handler_gateway_read_client import GatewayReadError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation as Op,
)
from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelCheckRun,
    ModelCheckRunAnnotationsResult,
    ModelCheckSuiteBranch,
    ModelCommitCheckRollupResult,
    ModelCommitCheckRunsResult,
    ModelCommitParentsResult,
    ModelGithubGatewayRequest,
    ModelMergedPrCandidate,
    ModelMergedPrResult,
    ModelMergedPrSearchResult,
    ModelPrFile,
    ModelPrFilesResult,
    ModelPrHeadFactsResult,
    ModelRequiredContextsResult,
    ModelRollupCheckRun,
)
from omnimarket.nodes.node_dod_verify.handlers import (
    handler_dod_evidence_github_effect as hd_mod,
)

_REAL_RUN = subprocess.run
_PAGE = "per_page=100"


def _run(argv: list[str]) -> str:
    if subprocess.run is _REAL_RUN:
        raise GatewayReadError(f"no fixture answers {argv}")
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise GatewayReadError(f"{argv[:2]} error: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()
        raise GatewayReadError(detail[:200] or f"non-zero exit ({done.returncode})")
    return done.stdout or ""


def _json(argv: list[str]) -> Any:
    out = _run(argv)
    try:
        return json.loads(out or "null")
    except json.JSONDecodeError as exc:
        raise GatewayReadError(f"unparseable JSON: {out[:200]}") from exc


def _object(argv: list[str]) -> dict[str, Any]:
    data = _json(argv)
    if not isinstance(data, dict):
        raise GatewayReadError("unparseable JSON")
    return data


def _lines(argv: list[str]) -> list[dict[str, Any]]:
    out = _run(argv)
    try:
        items = [json.loads(line) for line in out.splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise GatewayReadError(f"unparseable line: {out[:200]}") from exc
    return [item for item in items if isinstance(item, dict)]


def _api(path: str, jq: str = "") -> list[str]:
    return ["gh", "api", path, *(["--jq", jq] if jq else [])]


class GhFixtureGateway:
    """Answer one typed read from the command fixtures of an older suite."""

    def read(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        repo = request.repo
        number = request.pr_number or 0
        sha = request.head_sha or ""
        op = request.operation
        if op is Op.MERGED_PR:
            view = _object(
                [
                    "gh",
                    "pr",
                    "view",
                    str(number),
                    "--repo",
                    repo,
                    "--json",
                    "headRefName,baseRefName,headRefOid,state,mergedAt,mergeCommit",
                ]
            )
            commit = view.get("mergeCommit")
            return ModelMergedPrResult(
                repo=repo,
                pr_number=number,
                state=str(view.get("state") or "UNKNOWN"),
                merged=bool(view.get("mergedAt")),
                head_sha=str(view.get("headRefOid") or ""),
                head_ref=str(view.get("headRefName") or ""),
                base_ref=str(view.get("baseRefName") or ""),
                merge_commit_sha=commit.get("oid")
                if isinstance(commit, dict)
                else None,
                merged_at=view.get("mergedAt"),
            )
        if op is Op.MERGED_PR_SEARCH:
            listed = _json(
                [
                    "gh",
                    "pr",
                    "list",
                    "--repo",
                    repo,
                    "--search",
                    request.ticket_id or "",
                    "--state",
                    "merged",
                    "--json",
                    "number,title,headRefName",
                ]
            )
            return ModelMergedPrSearchResult(
                repo=repo,
                ticket_id=request.ticket_id or "",
                truncated=False,
                prs=[
                    ModelMergedPrCandidate(
                        number=item["number"],
                        title=str(item.get("title") or ""),
                        head_ref=str(item.get("headRefName") or ""),
                    )
                    for item in listed or []
                ],
            )
        if op is Op.PR_HEAD_FACTS:
            facts = _object(
                _api(
                    f"repos/{repo}/pulls/{number}",
                    "{head_sha: .head.sha, author: .user.login, "
                    "labels: [.labels[].name], title: .title}",
                )
            )
            return ModelPrHeadFactsResult(
                repo=repo,
                pr_number=number,
                head_sha=str(facts.get("head_sha") or ""),
                author=str(facts.get("author") or ""),
                labels=[str(label) for label in facts.get("labels") or []],
                title=str(facts.get("title") or ""),
            )
        if op is Op.PR_FILES:
            rows = _lines(
                [
                    "gh",
                    "api",
                    "--paginate",
                    f"repos/{repo}/pulls/{number}/files?{_PAGE}",
                    "--jq",
                    ".[] | {filename: .filename, status: .status}",
                ]
            )
            return ModelPrFilesResult(
                repo=repo,
                pr_number=number,
                truncated=False,
                files=[
                    ModelPrFile(filename=row["filename"], status=row["status"])
                    for row in rows
                ],
            )
        if op is Op.COMMIT_PARENTS:
            commit_data = _object(
                _api(f"repos/{repo}/commits/{sha}", "{parents: [.parents[].sha]}")
            )
            parents = commit_data.get("parents")
            if not isinstance(parents, list):
                raise GatewayReadError("the merge commit's parents are unreadable")
            return ModelCommitParentsResult(repo=repo, head_sha=sha, parents=parents)
        if op is Op.REQUIRED_CONTEXTS:
            return self._required_contexts(repo, request.branch or "")
        if op is Op.COMMIT_CHECK_ROLLUP:
            return self._rollup(repo, sha)
        if op is Op.COMMIT_CHECK_RUNS:
            listing = _object(
                [
                    "gh",
                    "api",
                    "-X",
                    "GET",
                    f"repos/{repo}/commits/{sha}/check-runs",
                    "-f",
                    f"check_name={request.check_name}",
                    "-f",
                    "filter=latest",
                    "-f",
                    "per_page=1",
                ]
            )
            return ModelCommitCheckRunsResult(
                repo=repo,
                head_sha=sha,
                truncated=False,
                check_runs=[
                    ModelCheckRun(
                        id=run.get("id") or 0,
                        name=str(run.get("name") or request.check_name),
                        status=str(run.get("status") or ""),
                        conclusion=run.get("conclusion"),
                    )
                    for run in listing.get("check_runs") or []
                ],
            )
        if op is Op.CHECK_RUN_ANNOTATIONS:
            raw = _json(
                _api(
                    f"repos/{repo}/check-runs/{request.check_run_id}/annotations?{_PAGE}"
                )
            )
            if not isinstance(raw, list):
                raise GatewayReadError("unparseable JSON")
            return ModelCheckRunAnnotationsResult(
                repo=repo,
                check_run_id=request.check_run_id or 0,
                truncated=False,
                messages=[str(item.get("message") or "") for item in raw],
            )
        raise GatewayReadError(f"no fixture answers {op.value}")

    @staticmethod
    def _required_contexts(repo: str, branch: str) -> ModelRequiredContextsResult:
        fields: dict[str, Any] = {}
        for key, path, names in (
            (
                "classic",
                f"repos/{repo}/branches/{branch}/protection/required_status_checks",
                hd_mod._required_check_names_from_classic,
            ),
            (
                "rule",
                f"repos/{repo}/rules/branches/{branch}",
                hd_mod._required_check_names_from_rules,
            ),
        ):
            detail_key = "classic_detail" if key == "classic" else "rules_detail"
            try:
                data = _json(_api(path))
            except GatewayReadError as exc:
                fields[detail_key] = str(exc)
                continue
            fields[f"{key}_contexts"] = sorted(names(data))
        return ModelRequiredContextsResult(repo=repo, branch=branch, **fields)

    @staticmethod
    def _rollup(repo: str, sha: str) -> ModelCommitCheckRollupResult:
        base = f"repos/{repo}/commits/{sha}"
        suites = _lines(
            [
                *_api(f"{base}/check-suites?{_PAGE}"),
                "--paginate",
                "--jq",
                ".check_suites[] | {id, head_branch}",
            ]
        )
        runs = _lines(
            [
                *_api(f"{base}/check-runs?{_PAGE}"),
                "--paginate",
                "--jq",
                ".check_runs[] | {name, status, conclusion, check_suite, id, completed_at}",
            ]
        )
        return ModelCommitCheckRollupResult(
            repo=repo,
            head_sha=sha,
            truncated=False,
            check_suites=[
                ModelCheckSuiteBranch(id=s["id"], head_branch=s.get("head_branch"))
                for s in suites
                if isinstance(s.get("id"), int)
            ],
            check_runs=[
                ModelRollupCheckRun(
                    id=run.get("id") or 0,
                    name=str(run.get("name") or ""),
                    status=str(run.get("status") or ""),
                    conclusion=run.get("conclusion"),
                    completed_at=run.get("completed_at"),
                    suite_id=(run.get("check_suite") or {}).get("id"),
                )
                for run in runs
            ],
        )
