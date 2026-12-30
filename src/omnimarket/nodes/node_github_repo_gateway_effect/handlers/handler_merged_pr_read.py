# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The gateway's merged_pr read and, when asked, the PR's original commits.

It is its own handler file so that the dispatcher reaches it without importing the
gateway handler, which imports the dispatcher.
"""

from __future__ import annotations

import re
from typing import Literal

from omnimarket.github_landing.github_landing_requests import (
    LIST_PAGE_SIZE,
    next_page_request,
    pull_request_request,
    split_repository,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
)
from omnimarket.models.github_landing.model_transport_error import (
    GitHubRateLimitedError,
    GitHubTransportError,
)
from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)
from omnimarket.models.model_github_gateway_io import (
    EnumPrCommitListUnknown,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
    ModelPrCommit,
    ModelPrCommitList,
)
from omnimarket.nodes.node_github_repo_gateway_effect.models.model_pr_commit_list_policy import (
    ModelPrCommitListPolicy,
)
from omnimarket.nodes.node_github_repo_gateway_effect.read_operations import (
    _MAX_PAGES,
    _checked,
    _nested_raw,
    _nested_str,
    _require,
)
from omnimarket.nodes.node_github_repo_gateway_effect.transport import (
    GitHubReadTransportProtocol,
)

_NODE = "node_github_repo_gateway_effect"
_COMMIT_SHA_PATTERN = re.compile(r"[0-9a-f]{40}")


def declared_commit_list_policy() -> ModelPrCommitListPolicy:
    """The commit list's bounds, as contract.yaml declares them."""
    return ModelPrCommitListPolicy.model_validate(
        lay_contract_section_under(_NODE, "pr_commit_list", {})
    )


# --- the merged_pr read (OMN-21146) and its commit list (OMN-28603) -------------


def read_merged_pr(
    transport: GitHubReadTransportProtocol, request: ModelGithubGatewayRequest
) -> ModelMergedPrResult:
    """PR state and merge details; with ``include_commits``, its original commits."""
    pr_number = _require(request.pr_number, "pr_number")
    pr = _pull_request_body(transport, request.repo, pr_number)
    result = _merged_pr_result(transport, request.repo, pr_number, pr)
    if not request.include_commits:
        return result
    commit_list = _read_pr_commit_list(transport, request.repo, pr, result)
    return result.model_copy(update={"commit_list": commit_list})


def _commits_request(repo: str, pr_number: int) -> ModelGithubHttpRequest:
    """GET the first page of a pull request's commits, oldest first."""
    owner, name = split_repository(repo)
    return ModelGithubHttpRequest(
        method="GET",
        path=f"/repos/{owner}/{name}/pulls/{pr_number}/commits?per_page={LIST_PAGE_SIZE}",
    )


def _pull_request_body(
    transport: GitHubReadTransportProtocol, repo: str, pr_number: int
) -> dict[str, object]:
    pr_request = pull_request_request(repo, pr_number)
    return _checked(pr_request, transport.send_sync(pr_request))


def _merged_pr_result(
    transport: GitHubReadTransportProtocol,
    repo: str,
    pr_number: int,
    pr: dict[str, object],
) -> ModelMergedPrResult:
    merged = bool(pr.get("merged", False))
    merge_sha = pr.get("merge_commit_sha")
    if merged and not isinstance(merge_sha, str):
        # OMN-19528: REST leaves the key out of a merged PR on the deployed
        # lane; GraphQL still names the merge commit.
        merge_sha = transport.fetch_pr_detail(repo, pr_number).get("mergeCommitOid")
    merged_at = pr.get("merged_at")
    return ModelMergedPrResult(
        repo=repo,
        pr_number=pr_number,
        state="MERGED" if merged else str(pr.get("state", "")).upper(),
        merged=merged,
        head_sha=_nested_str(pr.get("head"), "sha"),
        head_ref=_nested_str(pr.get("head"), "ref"),
        base_ref=_nested_str(pr.get("base"), "ref"),
        # GitHub also supplies a test merge SHA for an unmerged PR.
        merge_commit_sha=merge_sha if merged and isinstance(merge_sha, str) else None,
        merged_at=merged_at if isinstance(merged_at, str) else None,
    )


def _pr_identity(
    pr: dict[str, object], result: ModelMergedPrResult
) -> tuple[object, ...]:
    """What must not move while the commit pages are read."""
    return (
        _nested_raw(_nested_raw(pr.get("base"), "repo"), "full_name"),
        pr.get("number"),
        result.merged,
        result.head_sha,
        result.merge_commit_sha,
        pr.get("commits"),
    )


def _unknown_commit_list(
    reason: EnumPrCommitListUnknown,
    *,
    expected: int | None = None,
    read: int = 0,
) -> ModelPrCommitList:
    return ModelPrCommitList(
        complete=False, unknown_reason=reason, expected_count=expected, read_count=read
    )


def _read_pr_commit_list(
    transport: GitHubReadTransportProtocol,
    repo: str,
    pr: dict[str, object],
    result: ModelMergedPrResult,
) -> ModelPrCommitList:
    """The PR's original commits, complete only when nothing can be missing."""
    if not result.merged:
        return _unknown_commit_list(EnumPrCommitListUnknown.NOT_MERGED)
    expected = pr.get("commits")
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        return _unknown_commit_list(EnumPrCommitListUnknown.MISSING_COUNT)
    policy = declared_commit_list_policy()
    if expected >= policy.list_cap:
        return _unknown_commit_list(
            EnumPrCommitListUnknown.LIST_AT_CAP, expected=expected
        )

    items: list[object] = []
    page: ModelGithubHttpRequest | None = _commits_request(repo, result.pr_number)
    for _page in range(_MAX_PAGES):
        if page is None:
            break
        try:
            response = transport.send_sync(page)
            body = _checked(page, response)
        except GitHubRateLimitedError:
            raise
        except GitHubTransportError:
            return _unknown_commit_list(
                EnumPrCommitListUnknown.PAGE_UNREAD,
                expected=expected,
                read=len(items),
            )
        values = body.get("value")
        items.extend(values if isinstance(values, list) else [])
        page = next_page_request(response)

    def unknown(reason: EnumPrCommitListUnknown) -> ModelPrCommitList:
        return _unknown_commit_list(reason, expected=expected, read=len(items))

    after_pr = _pull_request_body(transport, repo, result.pr_number)
    after = _merged_pr_result(transport, repo, result.pr_number, after_pr)
    before_identity = _pr_identity(pr, result)
    if (
        before_identity != _pr_identity(after_pr, after)
        or None in before_identity
        or pr.get("number") != result.pr_number
    ):
        return unknown(EnumPrCommitListUnknown.CHANGED_WHILE_READING)

    commits: list[ModelPrCommit] = []
    for item in items:
        sha = _nested_raw(item, "sha")
        if not isinstance(sha, str) or not _COMMIT_SHA_PATTERN.fullmatch(sha):
            return unknown(EnumPrCommitListUnknown.MISSING_COMMIT_ID)
        message = _nested_raw(_nested_raw(item, "commit"), "message")
        if not isinstance(message, str) or not message.strip():
            return unknown(EnumPrCommitListUnknown.MISSING_MESSAGE)
        commits.append(ModelPrCommit(sha=sha, message=message))
    if len({commit.sha for commit in commits}) != len(commits):
        return unknown(EnumPrCommitListUnknown.DUPLICATE_COMMIT)
    if len(commits) != expected:
        return unknown(EnumPrCommitListUnknown.COUNT_MISMATCH)
    if commits[-1].sha != result.head_sha:
        return unknown(EnumPrCommitListUnknown.HEAD_NOT_LAST)
    if sum(len(c.message.encode()) for c in commits) > policy.max_message_bytes:
        return unknown(EnumPrCommitListUnknown.MESSAGES_TOO_LARGE)
    return ModelPrCommitList(
        complete=True,
        expected_count=expected,
        read_count=len(commits),
        commits=commits,
    )


class HandlerMergedPrRead:
    """EFFECT: read one pull request's merge details and, when asked, its commits."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def handle(
        self,
        request: ModelGithubGatewayRequest,
        transport: GitHubReadTransportProtocol,
    ) -> ModelMergedPrResult:
        """Answer one merged_pr request over the given transport."""
        return read_merged_pr(transport, request)


__all__: list[str] = [
    "HandlerMergedPrRead",
    "declared_commit_list_policy",
    "read_merged_pr",
]
