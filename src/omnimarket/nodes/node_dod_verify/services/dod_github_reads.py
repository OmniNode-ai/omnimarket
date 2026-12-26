# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The DoD evidence handler's GitHub reads, all through the gateway node (OMN-21146).

The ticket node's Done write runs ``node_dod_verify`` where there is no GitHub login
(a lab pod), so no read here may start the ``gh`` CLI. Each method asks
``node_github_repo_gateway_effect`` and returns ``(data, detail)``: ``data`` is
``None`` when the read gave no answer, and ``detail`` says why. An unread or cut
answer is never returned as a short one.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

from omnimarket.handlers.scm.handler_gateway_read_client import (
    DEFAULT_GATEWAY_TIMEOUT_S,
    GatewayReadError,
    HandlerGatewayReadClient,
)
from omnimarket.models.model_github_gateway_io import (
    MAX_LIST_LIMIT,
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelCheckRunAnnotationsResult,
    ModelCommitCheckRollupResult,
    ModelCommitCheckRunsResult,
    ModelCommitParentsResult,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
    ModelMergedPrSearchResult,
    ModelPrFilesResult,
    ModelPrHeadFactsResult,
    ModelRequiredContextsResult,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    budget_exhausted,
    budget_is_open,
    clamp_to_budget,
)


class DodGithubReads:
    """Typed gateway reads, returned in the shapes the evidence handler folds."""

    def __init__(self, gateway: HandlerGatewayReadClient) -> None:
        self._gateway = gateway

    def read(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        """One gateway read, cut to the time an open dispatch budget has left.

        Raises :class:`GatewayReadError` when the budget is spent or runs out
        while the read is in flight.
        """
        if not budget_is_open():
            return self._gateway.read(request)
        if budget_exhausted():
            raise GatewayReadError("dispatch budget spent before the gateway read")
        pool = ThreadPoolExecutor()
        try:
            pending = pool.submit(copy_context().run, self._gateway.read, request)
            return pending.result(timeout=clamp_to_budget(DEFAULT_GATEWAY_TIMEOUT_S))
        except TimeoutError as exc:
            raise GatewayReadError(
                "dispatch budget spent during the gateway read"
            ) from exc
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _read[ResultT](
        self,
        expected: type[ResultT],
        operation: EnumGithubGatewayOperation,
        repo: str,
        **fields: Any,
    ) -> tuple[ResultT | None, str]:
        try:
            result: GithubGatewayResult = self.read(
                ModelGithubGatewayRequest(operation=operation, repo=repo, **fields)
            )
        except (GatewayReadError, ValueError) as exc:
            return None, str(exc)[:200]
        if not isinstance(result, expected):
            return None, f"gateway answered {result.operation!r} for {operation.value}"
        if getattr(result, "truncated", False):
            return None, f"gateway {operation.value}: the list was cut"
        return result, ""

    def pr_view(self, repo: str, number: int) -> tuple[dict[str, object] | None, str]:
        read, detail = self._read(
            ModelMergedPrResult,
            EnumGithubGatewayOperation.MERGED_PR,
            repo,
            pr_number=number,
        )
        if read is None:
            return None, detail
        return {
            "state": read.state,
            "headRefName": read.head_ref,
            "baseRefName": read.base_ref,
            "headRefOid": read.head_sha,
            "mergedAt": read.merged_at,
            "mergeCommit": {"oid": read.merge_commit_sha}
            if read.merge_commit_sha
            else None,
        }, ""

    def pr_head_facts(
        self, repo: str, number: int
    ) -> tuple[dict[str, object] | None, str]:
        read, detail = self._read(
            ModelPrHeadFactsResult,
            EnumGithubGatewayOperation.PR_HEAD_FACTS,
            repo,
            pr_number=number,
        )
        if read is None:
            return None, detail
        return {
            "head_sha": read.head_sha,
            "author": read.author,
            "labels": list(read.labels),
            "title": read.title,
        }, ""

    def merged_prs_for_ticket(
        self, repo: str, ticket_id: str
    ) -> tuple[list[dict[str, object]] | None, str]:
        read, detail = self._read(
            ModelMergedPrSearchResult,
            EnumGithubGatewayOperation.MERGED_PR_SEARCH,
            repo,
            ticket_id=ticket_id,
        )
        if read is None:
            return None, detail
        return [
            {"number": pr.number, "title": pr.title, "headRefName": pr.head_ref}
            for pr in read.prs
        ], ""

    def pr_files(
        self, repo: str, number: int
    ) -> tuple[list[dict[str, object]] | None, str]:
        read, detail = self._read(
            ModelPrFilesResult,
            EnumGithubGatewayOperation.PR_FILES,
            repo,
            pr_number=number,
            limit=MAX_LIST_LIMIT,
        )
        if read is None:
            return None, detail
        return [{"filename": f.filename, "status": f.status} for f in read.files], ""

    def commit_parents(self, repo: str, sha: str) -> tuple[list[str] | None, str]:
        read, detail = self._read(
            ModelCommitParentsResult,
            EnumGithubGatewayOperation.COMMIT_PARENTS,
            repo,
            head_sha=sha,
        )
        return (None, detail) if read is None else (list(read.parents), "")

    def latest_check_run(
        self, repo: str, sha: str, name: str
    ) -> tuple[list[dict[str, object]] | None, str]:
        read, detail = self._read(
            ModelCommitCheckRunsResult,
            EnumGithubGatewayOperation.COMMIT_CHECK_RUNS,
            repo,
            head_sha=sha,
            check_name=name,
        )
        if read is None:
            return None, detail
        return [
            {"id": run.id, "status": run.status, "conclusion": run.conclusion}
            for run in read.check_runs
        ], ""

    def check_run_messages(
        self, repo: str, check_run_id: int
    ) -> tuple[list[dict[str, object]] | None, str]:
        read, detail = self._read(
            ModelCheckRunAnnotationsResult,
            EnumGithubGatewayOperation.CHECK_RUN_ANNOTATIONS,
            repo,
            check_run_id=check_run_id,
            limit=MAX_LIST_LIMIT,
        )
        if read is None:
            return None, detail
        return [{"message": message} for message in read.messages], ""

    def check_rollup(
        self, repo: str, sha: str
    ) -> tuple[tuple[dict[int, str | None], list[dict[str, object]]] | None, str]:
        """``(branch by suite id, latest check runs)`` of one commit."""
        read, detail = self._read(
            ModelCommitCheckRollupResult,
            EnumGithubGatewayOperation.COMMIT_CHECK_ROLLUP,
            repo,
            head_sha=sha,
        )
        if read is None:
            return None, detail
        suites = {s.id: s.head_branch or None for s in read.check_suites}
        runs: list[dict[str, object]] = [
            {
                "id": run.id,
                "name": run.name,
                "status": run.status,
                "conclusion": run.conclusion,
                "completed_at": run.completed_at,
                "check_suite": {"id": run.suite_id},
            }
            for run in read.check_runs
        ]
        return (suites, runs), ""

    def required_contexts(
        self, repo: str, branch: str
    ) -> tuple[object, str, object, str]:
        """``(classic, classic_detail, rules, rules_detail)``; a source that
        could not be read is ``None`` with its failure text."""
        read, detail = self._read(
            ModelRequiredContextsResult,
            EnumGithubGatewayOperation.REQUIRED_CONTEXTS,
            repo,
            branch=branch,
        )
        if read is None:
            return None, detail, None, detail
        rules: object = None
        if read.rule_contexts is not None:
            rules = [
                {
                    "type": "required_status_checks",
                    "parameters": {
                        "required_status_checks": [
                            {"context": name} for name in read.rule_contexts
                        ]
                    },
                }
            ]
        return (
            read.classic_contexts,
            read.classic_detail,
            rules,
            read.rules_detail,
        )


__all__: list[str] = ["DodGithubReads"]
