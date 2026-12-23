# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Distinguish an explicit null from an unread assignee on selected ticket reads."""

from __future__ import annotations

from typing import Any

ISSUE_CHAIN_QUERY = """
query GetIssueChain($identifier: String!, $confirm: Boolean! = false) {
  issue(id: $identifier) {
    identifier
    parent { identifier }
    project { id name }
    assignee @include(if: $confirm) { name }
  }
}
"""


def _matches(issue: dict[str, Any], ticket_id: str, expected: str) -> bool:
    if issue.get("identifier") != ticket_id or "assignee" not in issue:
        return False
    owner = issue["assignee"]
    if owner is None:
        return expected == ""
    return (
        isinstance(owner, dict)
        and bool(expected.strip())
        and owner.get("name") == expected
    )


def read_issue_chain(
    response: dict[str, Any], ticket_id: str, expected_assignee: str | None
) -> tuple[str, str, str]:
    issue = (response.get("data") or {}).get("issue")
    if not isinstance(issue, dict):
        raise LookupError(f"{ticket_id} not found in the project tracker")
    if expected_assignee is not None and (
        response.get("errors") or not _matches(issue, ticket_id, expected_assignee)
    ):
        raise ValueError("ticket assignee unread or inconsistent")
    parent = issue.get("parent") or {}
    project = issue.get("project") or {}
    return (
        str(parent.get("identifier") or ""),
        str(project.get("id") or ""),
        str(project.get("name") or ""),
    )
