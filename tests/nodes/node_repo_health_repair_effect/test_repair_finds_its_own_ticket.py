# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The repair effect finds its own ticket on the second run (OMN-28345).

The real ``LinearRepairHttpClient`` drives an in-memory GraphQL endpoint:
only ``_post`` is faked, on the instance. A second identical event must
come back ``ticket_created=False`` carrying the ref of the ticket the
first event opened, and a search that fails must surface as a
RuntimeError — a search failure read as "not found" is exactly what
opens a duplicate ticket.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_repo_health_repair_effect.handlers.handler_repo_health_repair import (
    HandlerRepoHealthRepairEffect,
    LinearRepairHttpClient,
)
from omnimarket.nodes.node_repo_health_repair_effect.models.model_repair_emitted_event import (
    ModelRepoHealthRepairEmittedEvent,
)
from tests.nodes.node_repo_health_repair_effect.test_handler_repo_health_repair_effect import (
    _command,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lane_intake_gate")]


class _FakeLinearGraphQL:
    """In-memory Linear GraphQL standing in for ``_post`` on the real client.

    Keeps every ``issueCreate`` payload verbatim and answers the reads the
    client issues — teams, parent issue, label resolution and creation, and
    the content-key search, matched on whichever field the query filters.
    """

    def __init__(self) -> None:
        self.create_variables: list[dict[str, Any]] = []
        self.issues: list[dict[str, Any]] = []
        self.labels: dict[str, str] = {}
        self.search_error: str | None = None
        self._next_issue_number = 70001
        self._next_label_number = 1

    def __call__(self, query: str, variables: dict[str, object]) -> dict[str, Any]:
        if "issueCreate" in query:
            return self._create_issue(variables)
        if "issueLabelCreate" in query:
            return self._create_label(variables)
        if "issueLabels" in query:
            return self._find_label(variables)
        if "teams" in query:
            return {"data": {"teams": {"nodes": [{"id": "team-omninode"}]}}}
        if "issue(id:" in query:
            return {"data": {"issue": {"id": "uuid-for-parent-OMN-13316"}}}
        return self._search(query, variables)

    def _create_issue(self, variables: dict[str, object]) -> dict[str, Any]:
        self.create_variables.append(dict(variables))
        identifier = f"OMN-{self._next_issue_number}"
        self._next_issue_number += 1
        self.issues.append(
            {
                "identifier": identifier,
                "description": str(variables.get("description", "")),
                "label_ids": self._label_ids(variables),
            }
        )
        return {"data": {"issueCreate": {"issue": {"identifier": identifier}}}}

    @staticmethod
    def _label_ids(variables: dict[str, object]) -> list[str]:
        label_ids = variables.get("labelIds", ())
        if not isinstance(label_ids, list):
            return []
        return [str(label_id) for label_id in label_ids]

    def _create_label(self, variables: dict[str, object]) -> dict[str, Any]:
        name = str(variables.get("name", ""))
        label_id = f"label-{self._next_label_number}"
        self._next_label_number += 1
        self.labels[name] = label_id
        return {"data": {"issueLabelCreate": {"issueLabel": {"id": label_id}}}}

    def _find_label(self, variables: dict[str, object]) -> dict[str, Any]:
        label_id = self.labels.get(str(variables.get("name", "")))
        nodes = [{"id": label_id}] if label_id is not None else []
        return {"data": {"issueLabels": {"nodes": nodes}}}

    def _search(self, query: str, variables: dict[str, object]) -> dict[str, Any]:
        if self.search_error is not None:
            raise RuntimeError(self.search_error)
        needle = self._filter_value(variables)
        if "labels: {" in query:
            matched = [
                issue for issue in self.issues if self._labels_match(issue, needle)
            ]
        elif "description" in query:
            matched = [
                issue for issue in self.issues if needle in str(issue["description"])
            ]
        else:
            matched = []
        nodes = [{"identifier": issue["identifier"]} for issue in matched]
        return {"data": {"issues": {"nodes": nodes}}}

    @staticmethod
    def _filter_value(variables: dict[str, object]) -> str:
        raw = variables.get("filter")
        if raw is None:
            raw = next(iter(variables.values()), "")
        return str(raw)

    def _labels_match(self, issue: dict[str, Any], needle: str) -> bool:
        names = {label_id: name for name, label_id in self.labels.items()}
        lowered = needle.lower()
        for label_id in issue["label_ids"]:
            name = str(names.get(label_id, ""))
            if label_id == needle or lowered in name.lower():
                return True
        return False


@pytest.mark.asyncio
async def test_finds_own_ticket_on_second_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second run finds the first run's ticket instead of opening another."""
    fake = _FakeLinearGraphQL()
    client = LinearRepairHttpClient(api_key="k")
    monkeypatch.setattr(client, "_post", fake)

    first = await HandlerRepoHealthRepairEffect(linear_client=client).handle(_command())
    second = await HandlerRepoHealthRepairEffect(linear_client=client).handle(
        _command()
    )

    assert isinstance(first, ModelRepoHealthRepairEmittedEvent)
    assert first.ticket_created is True
    assert isinstance(second, ModelRepoHealthRepairEmittedEvent)
    assert second.ticket_created is False
    assert second.repair_ticket_ref == first.repair_ticket_ref
    assert len(fake.create_variables) == 1


@pytest.mark.asyncio
async def test_finds_own_ticket_or_creates_nothing_when_search_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed search raises instead of reading as "not found": nothing opens."""
    fake = _FakeLinearGraphQL()
    fake.search_error = "linear search unavailable"
    client = LinearRepairHttpClient(api_key="k")
    monkeypatch.setattr(client, "_post", fake)

    with pytest.raises(RuntimeError):
        await HandlerRepoHealthRepairEffect(linear_client=client).handle(_command())
    assert fake.create_variables == []
