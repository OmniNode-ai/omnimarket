# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure GraphQL query text and response normalizers for the PR poller.

No I/O lives here; the HTTP transport stays in :mod:`omnimarket.github_api`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

# A page of 100 ends in HTTP 504 on a repository with many open pull requests; the reader walks the pages.
PR_GRAPHQL_QUERY = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN], first: 25, after: $after, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        id
        number
        title
        isDraft
        mergeable
        mergeStateStatus
        reviewDecision
        headRefName
        baseRefName
        headRefOid
        reviewThreads(first: 50) {
          nodes {
            isResolved
            comments(first: 20) {
              nodes {
                id
              }
            }
          }
        }
        files(first: 100) {
          nodes {
            path
          }
        }
        labels(first: 20) {
          nodes { name }
        }
        statusCheckRollup: commits(last: 1) {
          nodes {
            commit {
              oid
              statusCheckRollup {
                contexts(first: 100) {
                  nodes {
                    __typename
                    ... on StatusContext {
                      context
                      state
                      description
                      targetUrl
                    }
                    ... on CheckRun {
                      name
                      status
                      conclusion
                      detailsUrl
                    }
                  }
                  totalCount
                  pageInfo { hasNextPage endCursor }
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
ROLLUP_PAGE_QUERY = """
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
                description
                targetUrl
              }
              ... on CheckRun {
                name
                status
                conclusion
                detailsUrl
              }
            }
          }
        }
      }
    }
  }
}
"""


def read_rollup_contexts(
    run_query: Callable[[str, dict[str, object]], dict[str, Any]],
    owner: str,
    name: str,
    commit: dict[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    """Follow every page of the contexts of ``commit``, a head commit node.

    Returns the raw context nodes and how many were not read. The list is
    partial when a further page is left unread, when fewer rows were read than
    ``totalCount``, or when rows carry no ``totalCount``; a partial list counts
    at least one unread row. An error from ``run_query`` is not caught.
    """
    connection = (commit.get("statusCheckRollup") or {}).get("contexts") or {}
    head_oid = commit.get("oid")
    contexts: list[dict[str, Any]] = []
    total: int | None = None
    more = False
    asked: set[str] = set()
    while connection:
        page = connection.get("nodes") or []
        contexts.extend(node for node in page if node)
        page_total = connection.get("totalCount")
        if isinstance(page_total, int):
            total = max(total or 0, page_total)
        page_info = connection.get("pageInfo") or {}
        more = bool(page_info.get("hasNextPage"))
        cursor = page_info.get("endCursor")
        if not (more and head_oid and cursor and page) or cursor in asked:
            break
        asked.add(cursor)
        data = run_query(
            ROLLUP_PAGE_QUERY,
            {"owner": owner, "name": name, "oid": head_oid, "after": cursor},
        )
        head = (data.get("repository") or {}).get("object") or {}
        connection = (head.get("statusCheckRollup") or {}).get("contexts") or {}
    complete = not more and (not contexts if total is None else len(contexts) >= total)
    if complete:
        return contexts, 0
    return contexts, max((total or 0) - len(contexts), 1)


def read_open_pr_rollup(
    run_query: Callable[[str, dict[str, object]], dict[str, Any]],
    owner: str,
    name: str,
    commit_nodes: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Normalized check results of an open pull request's head, and the unread count."""
    commit = (commit_nodes[0].get("commit") or {}) if commit_nodes else {}
    contexts, unread = read_rollup_contexts(run_query, owner, name, commit)
    rollup = normalize_open_pr_rollup(contexts)
    if unread:
        rollup.append(_unread_contexts_row())
    return rollup, unread


def _unread_contexts_row() -> dict[str, Any]:
    """A required, unfinished row, so a partial list is never read as green."""
    return {
        "name": "status check contexts not read",
        "conclusion": "",
        "status": "UNREAD",
        "detailsUrl": "",
        "isRequired": True,
    }


def normalize_open_pr_rollup(
    rollup_nodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized_rollup: list[dict[str, Any]] = []
    for ctx in rollup_nodes:
        typename = ctx.get("__typename", "")
        if typename == "CheckRun":
            normalized_rollup.append(
                {
                    "name": ctx.get("name", ""),
                    "conclusion": (ctx.get("conclusion") or "").upper(),
                    "status": ctx.get("status", ""),
                    "detailsUrl": ctx.get("detailsUrl", ""),
                }
            )
        elif typename == "StatusContext":
            state = (ctx.get("state") or "").upper()
            normalized_rollup.append(
                {
                    "context": ctx.get("context", ""),
                    "conclusion": "SUCCESS" if state == "SUCCESS" else state,
                    "state": ctx.get("state", ""),
                    "detailsUrl": ctx.get("targetUrl", ""),
                }
            )
    for ctx in normalized_rollup:
        ctx["isRequired"] = True
    return normalized_rollup


def normalize_review_threads(
    raw_threads: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized_threads: list[dict[str, Any]] = []
    for thread in raw_threads:
        comment_nodes = ((thread.get("comments") or {}).get("nodes")) or []
        normalized_threads.append(
            {
                "isResolved": bool(thread.get("isResolved", False)),
                "comments": [
                    {"id": comment["id"]}
                    for comment in comment_nodes
                    if isinstance(comment, dict) and comment.get("id")
                ],
            }
        )
    return normalized_threads
