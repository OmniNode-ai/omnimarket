# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Minimal GitHub REST/GraphQL helper for omnimarket effect nodes.

The GitHub token is NEVER read from os.environ here.  All public functions
require an explicit ``token`` parameter — the caller resolves the value
through the contract-declared ``api_key_ref`` (ref name: ``GITHUB_TOKEN``)
via :func:`omnimarket.inference.secret_store_resolver.resolve_api_key` at
the effect boundary, then passes the resolved bare string here.

This keeps the I/O helper ignorant of env-var names (rule: no raw env reads
in infrastructure helpers).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from omnimarket.config.service_endpoints import GITHUB_GRAPHQL_URL, GITHUB_REST_URL
from omnimarket.handlers.github_pr_graphql import (
    PR_GRAPHQL_QUERY,
    normalize_open_pr_rollup,
    normalize_review_threads,
)
from omnimarket.models import model_release_asset_retry_policy as retry_policy

_GITHUB_REST = GITHUB_REST_URL
_GITHUB_GRAPHQL = GITHUB_GRAPHQL_URL
_GITHUB_API_VERSION = "2026-03-10"
_REQUEST_TIMEOUT = 30.0
_ASSET_RETRY_POLICY = retry_policy.load_release_asset_retry_policy()


class GitHubApiError(RuntimeError):
    """Raised when a GitHub API request fails.

    ``status_code`` carries the HTTP status when the failure originated from an
    :class:`urllib.error.HTTPError` (``None`` for network/decode failures). Callers
    that need to classify a specific status — e.g. HTTP 409 stale-metadata on a
    workflow-run cancel — branch on ``status_code`` rather than string-matching the
    message.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def split_repo(repo: str) -> tuple[str, str]:
    owner, sep, repo_name = repo.partition("/")
    if not owner or not sep or not repo_name:
        raise GitHubApiError(f"invalid repo slug: {repo!r}")
    return owner, repo_name


def _base_headers(token: str) -> dict[str, str]:
    """Build standard GitHub API headers from a resolved bearer token.

    Args:
        token: Resolved GitHub token value (never an env-var name).

    Returns:
        Header dict including Authorization, Accept, and API-version fields.
    """
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": _GITHUB_API_VERSION,
    }


def download_release_asset(url: str, to: Path) -> None:
    """Fetch a public release asset to ``to``, creating parent directories.

    This lives here rather than beside its caller because the imperative
    contract guard treats a raw HTTP call in a freestanding module as a
    violation, and this module is the one declared to make them
    (``freestanding_raw_http``, OMN-12750). No token is sent: a release asset
    on a public repository is readable unauthenticated, and the clean-container
    install path (OMN-19917) has no credential to offer.

    The caller is responsible for deciding whether the bytes are acceptable.
    Nothing here verifies them.

    Gateway failures get the attempts and delays declared in
    ``configs/release_asset_retry.v1.yaml``. The release host's edge replays a
    cold gateway failure for more than a minute, so the declared delays add up
    to more than that window. Other failures are returned immediately.

    Raises:
        GitHubApiError: On a non-https URL, or any HTTP or network failure.
    """
    if urllib.parse.urlsplit(url).scheme != "https":
        raise GitHubApiError(f"refusing a non-https asset URL: {url}")
    to.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, method="GET")
    attempts = _ASSET_RETRY_POLICY.attempts
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT) as resp:
                to.write_bytes(resp.read())
            return
        except urllib.error.HTTPError as exc:
            if exc.code not in _ASSET_RETRY_POLICY.statuses or attempt == attempts - 1:
                raise GitHubApiError(str(exc), status_code=exc.code) from exc
            exc.close()
            time.sleep(_ASSET_RETRY_POLICY.delays_seconds[attempt])
        except (urllib.error.URLError, OSError) as exc:
            raise GitHubApiError(str(exc)) from exc


def _rest_raw(
    method: str,
    path: str,
    *,
    token: str,
    body: dict[str, object] | None,
) -> bytes:
    """Send one REST request and return the raw response bytes."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = _base_headers(token)
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{_GITHUB_REST}{path}", data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT) as resp:
            return bytes(resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise GitHubApiError(detail or str(exc), status_code=exc.code) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise GitHubApiError(str(exc)) from exc


def rest_json(
    method: str,
    path: str,
    *,
    token: str,
    body: dict[str, object] | None = None,
) -> dict[str, Any]:
    """Execute a GitHub REST API call returning a JSON dict.

    Args:
        method: HTTP method (GET, POST, PATCH, …).
        path: API path starting with ``/`` (appended to https://api.github.com).
        token: Resolved GitHub bearer token.
        body: Optional JSON request body.

    Raises:
        GitHubApiError: On HTTP, network, or JSON decode failures.
    """
    raw = _rest_raw(method, path, token=token, body=body)

    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise GitHubApiError(f"invalid JSON response for {path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise GitHubApiError(f"unexpected JSON response type for {path}")
    return parsed


def rest_json_array(
    method: str,
    path: str,
    *,
    token: str,
    body: dict[str, object] | None = None,
) -> list[dict[str, Any]]:
    """Execute a GitHub REST API call returning a JSON array of objects.

    Sibling of :func:`rest_json` for the list-returning endpoints (e.g.
    ``pulls/{n}/files``, ``pulls/{n}/commits``) where the top-level payload is a
    JSON array rather than an object — ``rest_json`` rejects those with
    ``GitHubApiError`` by design (dict-only contract).

    ``body`` (OMN-15441) exists because array-returning endpoints are not all
    reads: ``POST /repos/{o}/{r}/issues/{n}/labels`` takes a request body and
    responds with the issue's full label ARRAY. Routing it through
    :func:`rest_json` tripped the dict-only contract on every call.

    Args:
        method: HTTP method (GET, POST, PATCH, …).
        path: API path starting with ``/`` (appended to https://api.github.com).
        token: Resolved GitHub bearer token.
        body: Optional JSON request body.

    Raises:
        GitHubApiError: On HTTP, network, or JSON decode failures.
    """
    raw = _rest_raw(method, path, token=token, body=body)

    if not raw:
        return []
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise GitHubApiError(f"invalid JSON response for {path}: {exc}") from exc
    if not isinstance(parsed, list):
        raise GitHubApiError(f"unexpected JSON response type for {path}")
    return parsed


def rest_no_content(
    method: str,
    path: str,
    *,
    token: str,
    body: dict[str, object] | None = None,
) -> None:
    """Execute a GitHub REST API call that returns no body (204/etc.).

    Args:
        method: HTTP method.
        path: API path starting with ``/``.
        token: Resolved GitHub bearer token.
        body: Optional JSON request body.

    Raises:
        GitHubApiError: On HTTP or network failures.
    """
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = _base_headers(token)
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{_GITHUB_REST}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT):
            return
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise GitHubApiError(detail or str(exc), status_code=exc.code) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise GitHubApiError(str(exc)) from exc


_ERROR_TEXT_LIMIT = 300
_HTML_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _bounded_error_text(raw: str) -> str:
    """Cut an error body to something a log line can carry.

    A non-JSON body (GitHub's HTML 5xx page) is reduced to its ``<title>``;
    anything else is truncated.
    """
    text = raw.strip()
    if text[:1] in ("{", "["):
        return text[:_ERROR_TEXT_LIMIT]
    match = _HTML_TITLE.search(text)
    if match:
        return " ".join(match.group(1).split())[:_ERROR_TEXT_LIMIT]
    return text[:_ERROR_TEXT_LIMIT]


def graphql(
    query: str,
    variables: dict[str, object],
    *,
    token: str,
) -> dict[str, Any]:
    """Execute a GitHub GraphQL query.

    Args:
        query: GraphQL query/mutation string.
        variables: Variables dict for the query.
        token: Resolved GitHub bearer token.

    Raises:
        GitHubApiError: On HTTP, network, JSON decode, or GraphQL error responses.
    """
    headers = _base_headers(token)
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        _GITHUB_GRAPHQL,
        data=json.dumps({"query": query, "variables": variables}).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = _bounded_error_text(exc.read().decode("utf-8", errors="replace"))
        raise GitHubApiError(
            f"HTTP {exc.code}: {detail}" if detail else str(exc),
            status_code=exc.code,
        ) from exc
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise GitHubApiError(str(exc)) from exc
    if body.get("errors"):
        raise GitHubApiError(json.dumps(body["errors"]))
    data = body.get("data")
    if not isinstance(data, dict):
        raise GitHubApiError("missing GraphQL data payload")
    return data


OPEN_PR_SUMMARY_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN], first: 50, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        title
        isDraft
        mergeStateStatus
        reviewDecision
        headRefName
      }
    }
  }
}
"""


class GitHubHttpTransport:
    """Reusable GitHub HTTP client using GraphQL for PRs and REST for protection.

    The caller must pass a resolved bearer token. This class deliberately raises
    ``GitHubApiError`` so node-specific adapters can translate failures into
    their own transport error contracts.
    """

    def __init__(self, token: str) -> None:
        if not token:
            raise RuntimeError(
                "GitHub token must not be empty. Resolve it via the contract "
                "api_key_ref before constructing GitHubHttpTransport."
            )
        self._token = token

    def _graphql(self, query: str, variables: dict[str, object]) -> dict[str, Any]:
        return graphql(query, variables, token=self._token)

    def _rest_get(self, path: str) -> dict[str, Any] | None:
        try:
            return rest_json("GET", path, token=self._token)
        except GitHubApiError as exc:
            if exc.status_code == 404:
                return None
            raise

    def fetch_open_prs(self, repo: str) -> list[dict[str, Any]]:
        """Fetch open PRs via GitHub GraphQL API."""
        owner, name = split_repo(repo)
        all_prs: list[dict[str, Any]] = []
        cursor: str | None = None

        while True:
            variables: dict[str, object] = {"owner": owner, "name": name}
            if cursor:
                variables["after"] = cursor

            data = self._graphql(PR_GRAPHQL_QUERY, variables)
            repo_data = data.get("repository")
            if not repo_data:
                break

            pr_conn = repo_data.get("pullRequests", {})
            nodes = pr_conn.get("nodes", [])
            for node in nodes:
                label_nodes = (node.get("labels") or {}).get("nodes", [])
                node["labels"] = [
                    {"name": ln["name"]} for ln in label_nodes if ln and "name" in ln
                ]

                commit_nodes = (node.get("statusCheckRollup") or {}).get("nodes") or []
                rollup_nodes: list[dict[str, Any]] = []
                if commit_nodes:
                    rollup_nodes = (
                        (commit_nodes[0].get("commit") or {}).get(
                            "statusCheckRollup", {}
                        )
                        or {}
                    ).get("contexts", {}).get("nodes", []) or []
                node["statusCheckRollup"] = normalize_open_pr_rollup(rollup_nodes)

                raw_threads = (node.get("reviewThreads") or {}).get("nodes") or []
                node["reviewThreads"] = normalize_review_threads(raw_threads)

                raw_files = (node.get("files") or {}).get("nodes") or []
                node["files"] = [
                    {"path": file_node["path"]}
                    for file_node in raw_files
                    if isinstance(file_node, dict) and file_node.get("path")
                ]
                all_prs.append(node)

            page_info = pr_conn.get("pageInfo", {})
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")

        return all_prs

    def fetch_open_pr_summaries(self, repo: str) -> list[dict[str, Any]]:
        """Fetch the six fields of every open PR, 50 per page, with no nested data."""
        owner, name = split_repo(repo)
        summaries: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            variables: dict[str, object] = {"owner": owner, "name": name}
            if cursor:
                variables["after"] = cursor
            data = self._graphql(OPEN_PR_SUMMARY_QUERY, variables)
            pr_conn = (data.get("repository") or {}).get("pullRequests") or {}
            summaries.extend(n for n in pr_conn.get("nodes") or [] if n)
            page_info = pr_conn.get("pageInfo") or {}
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")
        return summaries

    def fetch_open_prs_for_triage(self, repo: str) -> list[dict[str, Any]]:
        """Fetch open PR REST payloads augmented for deterministic triage.

        A failed PR list raises ``GitHubApiError``; the per-PR status and review
        reads degrade to their neutral values (see the two helpers below).
        """
        per_page = 100
        page = 1
        all_prs: list[dict[str, Any]] = []
        while True:
            batch = rest_json_array(
                "GET",
                f"/repos/{repo}/pulls?state=open&per_page={per_page}&page={page}",
                token=self._token,
            )
            all_prs.extend(batch)
            if len(batch) < per_page:
                break
            page += 1

        for pr in all_prs:
            pr_number = pr.get("number")
            if not isinstance(pr_number, int):
                continue
            head = pr.get("head")
            sha = str(head.get("sha", "")) if isinstance(head, dict) else ""
            pr["combined_status"] = self.fetch_combined_status(repo, sha)
            pr["review_states"] = self.fetch_review_states(repo, pr_number)
        return all_prs

    def fetch_combined_status(self, repo: str, sha: str) -> str:
        """Fetch the combined commit status for a head sha; ``pending`` if unreadable."""
        if not sha:
            return "pending"
        try:
            data = rest_json(
                "GET", f"/repos/{repo}/commits/{sha}/status", token=self._token
            )
        except GitHubApiError:
            return "pending"
        return str(data.get("state", "pending"))

    def fetch_review_states(self, repo: str, pr_number: int) -> list[str]:
        """Fetch each reviewer's latest approving or change-requesting state."""
        try:
            reviews = rest_json_array(
                "GET", f"/repos/{repo}/pulls/{pr_number}/reviews", token=self._token
            )
        except GitHubApiError:
            return []
        latest: dict[str, str] = {}
        for review in reviews:
            user = review.get("user")
            login = (
                str(user.get("login", "unknown"))
                if isinstance(user, dict)
                else "unknown"
            )
            state = str(review.get("state", ""))
            if state in {"APPROVED", "CHANGES_REQUESTED"}:
                latest[login] = state
        return list(latest.values())

    def fetch_branch_protection(self, repo: str) -> int | None:
        """Fetch required_approving_review_count via REST API."""
        data = self._rest_get(f"/repos/{repo}/branches/main/protection")
        if data is None:
            return None
        reviews = data.get("required_pull_request_reviews")
        if not isinstance(reviews, dict):
            return None
        raw = reviews.get("required_approving_review_count")
        if isinstance(raw, int):
            return raw
        return None
