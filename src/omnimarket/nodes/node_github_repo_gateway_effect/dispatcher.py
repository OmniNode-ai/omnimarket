# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Operation dispatcher for node_github_repo_gateway_effect.

Routes a validated request to exactly one read function and returns the
discriminated typed result. The dispatcher owns no read logic of its own — it
only maps ``operation`` to a read function, so the dispatch output is identical
to calling that read function directly.
"""

from __future__ import annotations

from omnimarket.models.github_landing.model_transport_error import (
    GitHubNotFoundError,
    GitHubRateLimitedError,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelNotFoundResult,
    ModelRateLimitedResult,
)
from omnimarket.nodes.node_github_repo_gateway_effect.read_operations import (
    read_artifacts,
    read_branch_protection,
    read_check_run_annotations,
    read_ci_checks,
    read_code_scanning_alerts,
    read_commit_check_rollup,
    read_commit_check_runs,
    read_commit_parents,
    read_commit_statuses,
    read_job_log_fill,
    read_job_log_tail,
    read_merge_commit_sha,
    read_merged_pr,
    read_merged_pr_search,
    read_open_pr_facts,
    read_open_prs_list,
    read_pr_files,
    read_pr_head_facts,
    read_pr_heads,
    read_pr_review_threads,
    read_pr_status,
    read_pr_text,
    read_releases,
    read_repo_file,
    read_required_contexts,
    read_review_gate,
    read_run_jobs,
    read_ticket_ref,
    read_workflow_runs,
)
from omnimarket.nodes.node_github_repo_gateway_effect.transport import (
    GitHubReadTransportProtocol,
)


def dispatch(
    request: ModelGithubGatewayRequest,
    transport: GitHubReadTransportProtocol,
) -> GithubGatewayResult:
    """Route a request to its read function and return the typed result."""
    op = request.operation
    if op is EnumGithubGatewayOperation.OPEN_PRS_LIST:
        return read_open_prs_list(transport, request.repo)
    if op is EnumGithubGatewayOperation.BRANCH_PROTECTION:
        return read_branch_protection(transport, request.repo)
    # OMN-20912 reads take the whole request: their bounds and filters live there.
    if op is EnumGithubGatewayOperation.WORKFLOW_RUNS:
        return read_workflow_runs(transport, request)
    if op is EnumGithubGatewayOperation.RUN_JOBS:
        return read_run_jobs(transport, request)
    if op is EnumGithubGatewayOperation.JOB_LOG_TAIL:
        return read_job_log_tail(transport, request)
    if op is EnumGithubGatewayOperation.JOB_LOG_FILL:
        return read_job_log_fill(transport, request)
    if op is EnumGithubGatewayOperation.ARTIFACTS:
        return read_artifacts(transport, request)
    if op is EnumGithubGatewayOperation.PR_TEXT:
        return read_pr_text(transport, request)
    if op is EnumGithubGatewayOperation.RELEASES:
        return read_releases(transport, request)
    if op is EnumGithubGatewayOperation.PR_HEADS:
        return read_pr_heads(transport, request)

    if op is EnumGithubGatewayOperation.COMMIT_CHECK_RUNS:
        return read_commit_check_runs(transport, request)
    if op is EnumGithubGatewayOperation.COMMIT_STATUSES:
        return read_commit_statuses(transport, request)
    if op is EnumGithubGatewayOperation.MERGED_PR:
        return read_merged_pr(transport, request)
    if op is EnumGithubGatewayOperation.REPO_FILE:
        return read_repo_file(transport, request)
    if op is EnumGithubGatewayOperation.CODE_SCANNING_ALERTS:
        return read_code_scanning_alerts(transport, request)
    if op is EnumGithubGatewayOperation.PR_REVIEW_THREADS:
        return read_pr_review_threads(transport, request)
    if op is EnumGithubGatewayOperation.OPEN_PR_FACTS:
        return read_open_pr_facts(transport, request)

    if op is EnumGithubGatewayOperation.PR_HEAD_FACTS:
        return read_pr_head_facts(transport, request)
    if op is EnumGithubGatewayOperation.PR_FILES:
        return read_pr_files(transport, request)
    if op is EnumGithubGatewayOperation.COMMIT_PARENTS:
        return read_commit_parents(transport, request)
    if op is EnumGithubGatewayOperation.MERGED_PR_SEARCH:
        return read_merged_pr_search(transport, request)
    if op is EnumGithubGatewayOperation.REQUIRED_CONTEXTS:
        return read_required_contexts(transport, request)
    if op is EnumGithubGatewayOperation.COMMIT_CHECK_ROLLUP:
        return read_commit_check_rollup(transport, request)
    if op is EnumGithubGatewayOperation.CHECK_RUN_ANNOTATIONS:
        return read_check_run_annotations(transport, request)

    # PR-scoped operations: the request validator guarantees pr_number is set.
    pr_number = request.pr_number
    if pr_number is None:  # defensive; validator already enforces this
        raise ValueError(f"operation {op.value!r} requires pr_number.")

    if op is EnumGithubGatewayOperation.PR_STATUS:
        return read_pr_status(transport, request.repo, pr_number)
    if op is EnumGithubGatewayOperation.CI_CHECKS:
        return read_ci_checks(transport, request.repo, pr_number)
    if op is EnumGithubGatewayOperation.REVIEW_GATE:
        return read_review_gate(transport, request.repo, pr_number)
    if op is EnumGithubGatewayOperation.MERGE_COMMIT_SHA:
        return read_merge_commit_sha(transport, request.repo, pr_number)
    if op is EnumGithubGatewayOperation.TICKET_REF:
        return read_ticket_ref(transport, request.repo, pr_number)

    raise ValueError(f"unhandled operation: {op!r}")  # pragma: no cover


__all__: list[str] = ["dispatch"]


def not_found_result(
    request: ModelGithubGatewayRequest, error: GitHubNotFoundError
) -> ModelNotFoundResult:
    """The typed answer for a read whose subject GitHub says does not exist (OMN-27042)."""
    if request.workflow is not None:
        name = request.workflow
    elif request.job_id is not None:
        name = f"job {request.job_id}"
    elif request.run_id is not None:
        name = f"run {request.run_id}"
    else:
        name = request.repo
    return ModelNotFoundResult(
        http_status=error.http_status,
        requested_operation=request.operation.value,
        repo=request.repo,
        name=name,
        detail=str(error),
    )


def rate_limited_result(
    request: ModelGithubGatewayRequest, error: GitHubRateLimitedError
) -> ModelRateLimitedResult:
    """The typed answer for a read GitHub's quota refused (OMN-26674)."""
    return ModelRateLimitedResult(
        http_status=error.http_status,
        requested_operation=request.operation.value,
        repo=request.repo,
        retry_after_seconds=error.retry_after_seconds,
        remaining=error.remaining,
        detail=str(error),
    )


def dispatch_typed(
    request: ModelGithubGatewayRequest,
    transport: GitHubReadTransportProtocol,
) -> GithubGatewayResult:
    """Dispatch, answering an expected 404 as not_found and a quota refusal as rate_limited."""
    try:
        return dispatch(request, transport)
    except GitHubNotFoundError as exc:
        return not_found_result(request, exc)
    except GitHubRateLimitedError as exc:
        return rate_limited_result(request, exc)
