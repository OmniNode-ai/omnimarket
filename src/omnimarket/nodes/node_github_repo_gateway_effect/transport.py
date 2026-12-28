# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read transport for node_github_repo_gateway_effect.

Defines the narrow read surface the gateway's read functions depend on and a
real implementation that REUSES the existing typed GitHub transport — never a
subprocess ``gh`` shell-out:

* repo-scoped reads (``fetch_open_pr_summaries`` / ``fetch_branch_protection``) delegate
  verbatim to :class:`GitHubHttpTransport`;
* PR-scoped reads use the module-level :func:`omnimarket.github_api.graphql`
  helper with a single-PR query, normalized to the same stable shapes
  ``GitHubHttpTransport`` produces;
* the Actions, PR-text and release reads (OMN-20912) send typed
  :class:`ModelGithubHttpRequest` objects through the shared landing transport
  (``omnimarket.github_landing``), the send path the landing effect uses, so a
  response arrives with its headers (``Link`` paging) and a log or archive body
  is read under a byte cap.

The token is passed in already-resolved; this module never reads any process
environment variable.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol, cast, runtime_checkable

from pydantic import SecretStr

from omnimarket.github_api import (
    GitHubApiError,
    GitHubHttpTransport,
    graphql,
    split_repo,
)
from omnimarket.github_landing.github_landing_transport import (
    GithubLandingTransportError,
    JobLogWindow,
    UrllibGithubLandingTransport,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubBytesResponse,
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.github_landing.model_transport_error import GitHubTransportError

# Single-PR query mirroring the fields the read functions consume. Uses the same
# inline-fragment shape as the merge-sweep list query (fragments live inside
# contexts.nodes to avoid GitHub's cannotSpreadFragment error).
_PR_DETAIL_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number
      title
      isDraft
      mergeable
      mergeStateStatus
      reviewDecision
      headRefName
      baseRefName
      merged
      mergeCommit { oid }
      reviewThreads(first: 100) {
        nodes { isResolved }
      }
      commits(last: 1) {
        nodes {
          commit {
            oid
            statusCheckRollup {
              state
              contexts(first: 100) {
                totalCount
                pageInfo { hasNextPage endCursor }
                nodes {
                  __typename
                  ... on StatusContext {
                    context
                    state
                  }
                  ... on CheckRun {
                    name
                    status
                    conclusion
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""

# Later pages are read on the first page's commit by oid, so a push between
# pages cannot mix the contexts of two heads.
_ROLLUP_PAGE_QUERY = """
query($owner: String!, $name: String!, $oid: GitObjectID!, $after: String!) {
  repository(owner: $owner, name: $name) {
    object(oid: $oid) {
      ... on Commit {
        statusCheckRollup {
          contexts(first: 100, after: $after) {
            totalCount
            pageInfo { hasNextPage endCursor }
            nodes {
              __typename
              ... on StatusContext {
                context
                state
              }
              ... on CheckRun {
                name
                status
                conclusion
              }
            }
          }
        }
      }
    }
  }
}
"""


@runtime_checkable
class GitHubReadTransportProtocol(Protocol):
    """The narrow read surface the gateway's read functions depend on."""

    def fetch_open_prs(self, repo: str) -> list[dict[str, Any]]:
        """Return open PRs for ``repo`` (org/name)."""
        ...

    def fetch_open_pr_summaries(self, repo: str) -> list[dict[str, Any]]:
        """Return number, title, isDraft, mergeStateStatus, reviewDecision and
        headRefName of every open PR for ``repo`` (org/name), with no nested data."""
        ...

    def fetch_branch_protection(self, repo: str) -> int | None:
        """Return required approving review count for the default branch."""
        ...

    def fetch_pr_detail(self, repo: str, pr_number: int) -> dict[str, Any]:
        """Return a normalized detail dict for a single PR.

        Shape::

            {
              "number": int, "title": str, "isDraft": bool,
              "mergeable": str, "mergeStateStatus": str,
              "reviewDecision": str | None,
              "headRefName": str, "baseRefName": str,
              "merged": bool, "mergeCommitOid": str | None,
              "reviewThreads": [{"isResolved": bool}, ...],
              "statusCheckRollup": [
                  {"name": str, "conclusion": str, "status": str,
                   "isRequired": bool}, ...
              ],
              "rollupState": str,   # SUCCESS/FAILURE/PENDING/... or ""
              # Contexts the head has and this read did not get; above 0
              # means the list is partial.
              "rollupUnread": int,
            }
        """
        ...

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        """Send one typed request; any HTTP status comes back whole."""
        ...

    def send_bytes_sync(
        self,
        request: ModelGithubHttpRequest,
        *,
        limit: int,
        keep: Literal["head", "tail"],
    ) -> ModelGithubBytesResponse:
        """Send one GET whose body is bytes, read under ``limit``."""
        ...

    def send_bytes_window_sync(
        self, request: ModelGithubHttpRequest, *, window: JobLogWindow
    ) -> ModelGithubBytesResponse:
        """Send one GET whose body is a log, kept through ``window``."""
        ...


def _normalize_rollup_contexts(
    rollup_nodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize StatusContext | CheckRun union nodes to a stable dict shape.

    Mirrors GitHubHttpTransport's normalization so PR-scoped and repo-scoped reads
    speak the same contexts vocabulary.
    """
    normalized: list[dict[str, Any]] = []
    for ctx in rollup_nodes:
        typename = ctx.get("__typename", "")
        if typename == "CheckRun":
            normalized.append(
                {
                    "name": ctx.get("name", ""),
                    "conclusion": (ctx.get("conclusion") or "").upper(),
                    "status": ctx.get("status", ""),
                }
            )
        elif typename == "StatusContext":
            state = (ctx.get("state") or "").upper()
            normalized.append(
                {
                    "name": ctx.get("context", ""),
                    "conclusion": "SUCCESS" if state == "SUCCESS" else state,
                    "status": ctx.get("state", ""),
                }
            )
    # GitHub GraphQL does not expose isRequired on the rollup; treat all as
    # required for safety (the classifier's empty-set case is already handled).
    for ctx in normalized:
        ctx["isRequired"] = True
    return normalized


class RealGitHubReadTransport(GitHubReadTransportProtocol):
    """Real transport reusing GitHubHttpTransport + the github_api graphql helper."""

    def __init__(self, token: str) -> None:
        if not token:
            raise RuntimeError(
                "GitHub token must not be empty. Resolve it via the contract "
                "api_key_ref before constructing RealGitHubReadTransport."
            )
        self._token = token
        self._client = GitHubHttpTransport(token)
        self._sender = UrllibGithubLandingTransport(SecretStr(token))

    def send_sync(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        try:
            return self._sender.send_sync(request)
        except GithubLandingTransportError as exc:
            raise GitHubTransportError(f"GitHub request failed: {exc}") from exc

    def send_bytes_sync(
        self,
        request: ModelGithubHttpRequest,
        *,
        limit: int,
        keep: Literal["head", "tail"],
    ) -> ModelGithubBytesResponse:
        try:
            return self._sender.send_bytes_sync(request, limit=limit, keep=keep)
        except GithubLandingTransportError as exc:
            raise GitHubTransportError(f"GitHub request failed: {exc}") from exc

    def send_bytes_window_sync(
        self, request: ModelGithubHttpRequest, *, window: JobLogWindow
    ) -> ModelGithubBytesResponse:
        try:
            return self._sender.send_bytes_window_sync(request, window=window)
        except GithubLandingTransportError as exc:
            raise GitHubTransportError(f"GitHub request failed: {exc}") from exc

    def fetch_open_prs(self, repo: str) -> list[dict[str, Any]]:
        try:
            return self._client.fetch_open_prs(repo)
        except GitHubApiError as exc:
            raise GitHubTransportError(f"GitHub request failed: {exc}") from exc

    def fetch_open_pr_summaries(self, repo: str) -> list[dict[str, Any]]:
        try:
            return self._client.fetch_open_pr_summaries(repo)
        except GitHubApiError as exc:
            raise GitHubTransportError(f"GitHub request failed: {exc}") from exc

    def fetch_branch_protection(self, repo: str) -> int | None:
        try:
            return self._client.fetch_branch_protection(repo)
        except GitHubApiError as exc:
            raise GitHubTransportError(f"GitHub request failed: {exc}") from exc

    def fetch_pr_detail(self, repo: str, pr_number: int) -> dict[str, Any]:
        owner, name = split_repo(repo)
        try:
            data = graphql(
                _PR_DETAIL_QUERY,
                {"owner": owner, "name": name, "number": pr_number},
                token=self._token,
            )
        except GitHubApiError as exc:
            raise GitHubTransportError(f"GitHub request failed: {exc}") from exc
        pr = ((data.get("repository") or {}).get("pullRequest")) or {}
        if not pr:
            raise RuntimeError(f"PR not found: {repo}#{pr_number}")

        commit_nodes = (pr.get("commits") or {}).get("nodes") or []
        rollup_obj: dict[str, Any] = {}
        if commit_nodes:
            rollup_obj = (commit_nodes[0].get("commit") or {}).get(
                "statusCheckRollup"
            ) or {}
        rollup_contexts: list[dict[str, Any]] = []
        rollup_unread = 0
        if rollup_obj:
            head_oid = str((commit_nodes[0].get("commit") or {}).get("oid") or "")
            rollup_contexts, rollup_unread = self._read_rollup_contexts(
                owner, name, head_oid, rollup_obj.get("contexts") or {}
            )

        thread_nodes = (pr.get("reviewThreads") or {}).get("nodes") or []
        review_threads = [
            {"isResolved": bool(t.get("isResolved", False))} for t in thread_nodes
        ]

        merge_commit = pr.get("mergeCommit") or {}
        return {
            "number": pr.get("number", pr_number),
            "title": pr.get("title", ""),
            "isDraft": bool(pr.get("isDraft", False)),
            "mergeable": pr.get("mergeable", "UNKNOWN"),
            "mergeStateStatus": pr.get("mergeStateStatus", "UNKNOWN"),
            "reviewDecision": pr.get("reviewDecision"),
            "headRefName": pr.get("headRefName", ""),
            "baseRefName": pr.get("baseRefName", ""),
            "merged": bool(pr.get("merged", False)),
            "mergeCommitOid": merge_commit.get("oid")
            if isinstance(merge_commit, dict)
            else None,
            "reviewThreads": review_threads,
            "statusCheckRollup": rollup_contexts,
            "rollupState": (rollup_obj.get("state") or "").upper(),
            "rollupUnread": rollup_unread,
        }

    def _read_rollup_contexts(
        self, owner: str, name: str, head_oid: str, connection: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], int]:
        """Follow every page of a head's contexts, starting at ``connection``.

        Returns the normalized contexts and how many were not read. The list is
        partial when fewer rows were read than GitHub's ``totalCount``, there is
        no ``totalCount`` to compare with, or a further page was left unread; a
        partial list counts at least one unread row.
        """
        rollup_limits = cast(
            "dict[str, int]",
            load_packaged_contract_section(
                "node_github_repo_gateway_effect", "check_rollup"
            ),
        )
        max_pages = rollup_limits["max_context_pages"]
        nodes: list[dict[str, Any]] = []
        total: object = None
        more = False
        for page in range(1, max_pages + 1):
            total = connection.get("totalCount")
            nodes.extend(n for n in connection.get("nodes") or [] if n)
            page_info = connection.get("pageInfo") or {}
            more = bool(page_info.get("hasNextPage"))
            cursor = page_info.get("endCursor")
            if not (more and cursor and head_oid) or page == max_pages:
                break
            try:
                data = graphql(
                    _ROLLUP_PAGE_QUERY,
                    {"owner": owner, "name": name, "oid": head_oid, "after": cursor},
                    token=self._token,
                )
            except GitHubApiError as exc:
                raise GitHubTransportError(f"GitHub request failed: {exc}") from exc
            commit = (data.get("repository") or {}).get("object") or {}
            connection = (commit.get("statusCheckRollup") or {}).get("contexts") or {}
            if not connection:
                break
        contexts = _normalize_rollup_contexts(nodes)
        if isinstance(total, int) and len(contexts) >= total and not more:
            return contexts, 0
        expected = total if isinstance(total, int) else 0
        return contexts, max(expected - len(contexts), 1)


__all__: list[str] = [
    "GitHubReadTransportProtocol",
    "RealGitHubReadTransport",
]
