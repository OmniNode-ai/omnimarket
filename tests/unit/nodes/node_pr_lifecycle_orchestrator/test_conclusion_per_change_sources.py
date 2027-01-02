# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two sources of a conclusion: the merge step's answer and the read (OMN-28672).

The merge effect and adapter say what they did and never "merged" for a request
that only queued or armed. The batched read names what it answers for. No
network: the adapter's ``gh`` runner and the GraphQL call are replaced.
"""

from __future__ import annotations

import importlib
import json
import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_pr_lifecycle_merge_effect.handlers.adapter_github_merge_queue import (
    GitHubMergeQueueAdapter,
)
from omnimarket.nodes.node_pr_lifecycle_merge_effect.handlers.handler_pr_lifecycle_merge import (
    HandlerPrLifecycleMerge,
)
from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_command import (
    ModelPrMergeCommand,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.handlers.handler_pr_watcher_closure_reconcile import (
    HandlerPrWatcherClosureReconcile,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.models.model_pr_watcher_closure_reconcile import (
    ModelPrWatcherClosureReconcileRequest,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.protocols.github_graphql_node_states_reader import (
    GithubGraphqlNodeStatesReader,
)

pytestmark = pytest.mark.unit

REPO = "acme-test/widget"
AT = "2030-01-02T03:04:05Z"
_SAYS_MERGED = re.compile(r"\bmerged\b", re.IGNORECASE)


def command(**overrides: Any) -> ModelPrMergeCommand:
    values: dict[str, Any] = {
        "correlation_id": uuid4(),
        "pr_number": 7,
        "repo": REPO,
        "triage_verdict": "green",
        "use_merge_queue": True,
        "pr_title": "invented change",
        "requested_at": datetime.now(tz=UTC),
    }
    values.update(overrides)
    return ModelPrMergeCommand(**values)


class Adapter:
    def __init__(
        self, action: str, comment_fails: bool = False, fails: bool = False
    ) -> None:
        self.action = action
        self.comment_fails = comment_fails
        self.fails = fails
        self.comments: list[str] = []

    async def merge_pr(self, repo: str, pr_number: int, use_merge_queue: bool) -> Any:
        if self.fails:
            raise RuntimeError("invented refusal")
        receipt = importlib.import_module(
            "omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_receipt"
        )
        return receipt.ModelPrMergeReceipt(
            node_id="N7", action=self.action, detail=f"invented {self.action}"
        )

    async def post_pr_comment(self, repo: str, pr_number: int, body: str) -> None:
        if self.comment_fails:
            raise RuntimeError("invented comment failure")
        self.comments.append(body)


def answer(result: Any) -> dict[str, Any]:
    payload: dict[str, Any] = result.model_dump(mode="json")
    assert "merged" not in payload, "the answer still carries the boolean merged"
    return payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "phrases"),
    [
        ("enqueued", ("placed in the merge queue",)),
        ("auto_merge_armed", ("merge requested",)),
        ("already_queued", ("placed in the merge queue", "merge requested")),
    ],
)
async def test_the_effect_says_what_it_did_and_never_merged(
    action: str, phrases: tuple[str, ...], caplog: pytest.LogCaptureFixture
) -> None:
    adapter = Adapter(action)
    with caplog.at_level(logging.DEBUG):
        result = await HandlerPrLifecycleMerge(github_adapter=adapter).handle(command())

    payload = answer(result)
    assert (payload["action"], payload["node_id"]) == (action, "N7")
    assert not _SAYS_MERGED.search(json.dumps(payload))
    assert not _SAYS_MERGED.search(caplog.text)
    assert len(adapter.comments) == 1
    body = adapter.comments[0].lower()
    assert "auto-merged" not in body
    assert any(phrase in body for phrase in phrases)
    assert "correlation" in body


@pytest.mark.asyncio
async def test_preview_through_the_effect_is_preview_and_calls_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    adapter = Adapter("enqueued")
    with caplog.at_level(logging.DEBUG):
        result = await HandlerPrLifecycleMerge(github_adapter=adapter).handle(
            command(dry_run=True)
        )

    payload = answer(result)
    assert payload["action"] == "preview"
    assert not _SAYS_MERGED.search(json.dumps(payload))
    assert not _SAYS_MERGED.search(caplog.text)
    assert adapter.comments == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "adapter", "action"),
    [
        ({"triage_verdict": "red"}, Adapter("enqueued"), "failed"),
        ({"pr_title": "do not merge: invented"}, Adapter("enqueued"), "held"),
        ({}, Adapter("enqueued", fails=True), "failed"),
        ({}, None, "failed"),
    ],
    ids=["not_green", "held", "adapter_raises", "no_adapter"],
)
async def test_the_effect_types_every_refusal(
    overrides: dict[str, Any], adapter: Adapter | None, action: str
) -> None:
    result = await HandlerPrLifecycleMerge(github_adapter=adapter).handle(
        command(**overrides)
    )

    assert answer(result)["action"] == action


@pytest.mark.asyncio
async def test_a_failed_comment_keeps_the_action_and_the_node_id() -> None:
    result = await HandlerPrLifecycleMerge(
        github_adapter=Adapter("enqueued", comment_fails=True)
    ).handle(command())

    payload = answer(result)
    assert (payload["action"], payload["node_id"]) == ("enqueued", "N7")
    assert payload["error"] is None


class Gh(GitHubMergeQueueAdapter):
    """The real adapter over an invented ``gh``."""

    def __init__(self, enqueue: tuple[int, str, str]) -> None:
        super().__init__()
        self.enqueue = enqueue

    async def _run(
        self,
        argv: list[str],
        *,
        context: str,
        check: bool = True,
        timeout_s: float = 30.0,
    ) -> tuple[int, str, str]:
        if argv[:3] == ["gh", "pr", "view"]:
            return 0, json.dumps({"id": "N7"}), ""
        if context == "enqueuePullRequest":
            return self.enqueue
        return 0, "{}", ""


def queued_at(position: int) -> tuple[int, str, str]:
    entry = {"data": {"enqueuePullRequest": {"mergeQueueEntry": {}}}}
    entry["data"]["enqueuePullRequest"]["mergeQueueEntry"]["position"] = position
    return 0, json.dumps(entry), ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enqueue", "use_queue", "action"),
    [
        (queued_at(2), True, "enqueued"),
        ((1, "", "Pull request is already in the queue"), True, "already_queued"),
        (
            (1, "", "Merge queue is not enabled for this branch"),
            True,
            "auto_merge_armed",
        ),
        (queued_at(1), False, "auto_merge_armed"),
    ],
    ids=["enqueued", "already_queued", "no_queue", "without_queue"],
)
async def test_the_adapter_carries_the_node_id_and_types_its_action(
    enqueue: tuple[int, str, str], use_queue: bool, action: str
) -> None:
    receipt: Any = await Gh(enqueue).merge_pr(REPO, 7, use_queue)

    assert getattr(receipt, "node_id", None) == "N7", "the node id is dropped"
    assert receipt.action.value == action


def node(
    node_id: str | None = "N1",
    number: int = 1,
    state: str = "MERGED",
    merged_at: Any = AT,
    **overrides: Any,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": node_id,
        "state": state,
        "mergedAt": merged_at,
        "closedAt": None,
        "number": number,
        "baseRefName": "trunk",
        "repository": {"nameWithOwner": REPO},
    }
    value.update(overrides)
    return value


class Graphql:
    def __init__(self, nodes: Sequence[Any]) -> None:
        self.nodes = list(nodes)
        self.queries: list[str] = []

    def __call__(self, query: str, variables: Any, *, token: str) -> dict[str, Any]:
        self.queries.append(query)
        return {"nodes": self.nodes}


def read_states(ids: list[str], nodes: Sequence[Any]) -> Any:
    return GithubGraphqlNodeStatesReader("invented", call=Graphql(nodes)).read_states(
        ids
    )


def test_the_read_asks_for_and_returns_the_identity_of_each_change() -> None:
    graphql = Graphql([node()])
    states = GithubGraphqlNodeStatesReader("invented", call=graphql).read_states(["N1"])

    for word in ("nameWithOwner", "number", "baseRefName", "mergedAt", "state"):
        assert word in graphql.queries[0]
    state = states["N1"]
    assert state is not None
    assert (
        getattr(state, "repository", None),
        getattr(state, "pr_number", None),
        getattr(state, "base_ref_name", None),
        state.state,
        state.merged_at,
    ) == (REPO, 1, "trunk", "MERGED", AT)


@pytest.mark.parametrize("returned", ["N9", None])
def test_a_wrong_or_missing_returned_id_is_unread(returned: str | None) -> None:
    assert read_states(["N1"], [node(node_id=returned)])["N1"] is None


def test_answers_are_never_taken_by_their_place_in_the_list() -> None:
    states = read_states(["N1", "N2"], [node("N2", 2), node("N1", 1)])

    for node_id, number in (("N1", 1), ("N2", 2)):
        state = states.get(node_id)
        assert state is None or getattr(state, "pr_number", None) == number


@pytest.mark.parametrize(
    "malformed",
    [
        node("N2", 2, merged_at=12),
        node("N2", 2, state="SOMETHING"),
        node("N2", number="two"),
        node("N2", 2, repository="acme-test/widget"),
        "not a node",
        None,
    ],
    ids=["time", "state", "number", "repository", "text", "null"],
)
def test_a_malformed_node_does_not_take_its_neighbour_with_it(malformed: Any) -> None:
    try:
        states = read_states(["N1", "N2"], [node(), malformed])
    except ValueError:
        pytest.fail("one malformed node failed the whole batch")

    assert states["N1"] is not None
    assert states.get("N2") is None


class Container:
    def __init__(self, reader: Any) -> None:
        self.reader = reader

    def get_service(self, _: Any) -> Any:
        return self.reader


@pytest.mark.parametrize(
    "nodes",
    [
        [node("N9", 9), node("N2", 2, state="OPEN", merged_at=None)],
        [node("N2", 2, state="OPEN", merged_at=None), node("N1", 1)],
    ],
    ids=["foreign_id", "swapped"],
)
def test_the_watcher_never_closes_a_record_from_another_answer(
    nodes: list[dict[str, Any]], tmp_path: Path
) -> None:
    state_path = tmp_path / "state.json"
    records = {
        f"widget#{n}": {"facts": {"state": "OPEN", "node_id": f"N{n}"}} for n in (1, 2)
    }
    state_path.write_text(json.dumps({"prs": records}), encoding="utf-8")
    reader = GithubGraphqlNodeStatesReader("invented", call=Graphql(nodes))

    container: Any = Container(reader)
    HandlerPrWatcherClosureReconcile(container).handle(
        ModelPrWatcherClosureReconcileRequest(state_path=str(state_path), now=AT)
    )

    facts = json.loads(state_path.read_text(encoding="utf-8"))["prs"]
    assert facts["widget#2"]["facts"]["state"] == "OPEN"
    if nodes[0]["id"] == "N9":
        assert facts["widget#1"]["facts"]["state"] == "OPEN"
