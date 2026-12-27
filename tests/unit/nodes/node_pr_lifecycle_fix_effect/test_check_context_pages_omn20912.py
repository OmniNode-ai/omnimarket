# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Both readers take every status check context of a head (OMN-20912).

The recorded answers span two pages of contexts, with the failure on the second.
The fake answers only the fields each query selects.
"""

from __future__ import annotations

import copy
import re
from typing import Any

import pytest

from omnimarket import github_api
from omnimarket.nodes.node_merge_sweep_compute.consumer import _required_check_state
from omnimarket.nodes.node_pr_lifecycle_fix_effect.handlers import (
    adapter_github_cli as adapter_module,
)

pytestmark = pytest.mark.unit

_HEAD = "a" * 40
_FAILED_RUN_PATH = "/repos/example/example/actions/runs/999/rerun-failed-jobs"


def _check(index: int, conclusion: str = "SUCCESS", run: int = 1) -> dict[str, Any]:
    return {
        "__typename": "CheckRun",
        "name": f"check-{index}",
        "status": "COMPLETED",
        "conclusion": conclusion,
        "detailsUrl": f"https://github.com/example/example/actions/runs/{run}/job/{index}",
    }


_FIRST = [_check(i) for i in range(100)]
_SECOND = [_check(100, "FAILURE", run=999)]


def _page(
    nodes: list[dict[str, Any]], total: int, cursor: str | None = None
) -> dict[str, Any]:
    return {
        "totalCount": total,
        "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
        "nodes": nodes,
    }


def _commit(connection: dict[str, Any]) -> dict[str, Any]:
    return {"oid": _HEAD, "statusCheckRollup": {"contexts": connection}}


def _later(connection: dict[str, Any] | None) -> dict[str, Any]:
    rollup = None if connection is None else {"contexts": connection}
    return {"repository": {"object": {"statusCheckRollup": rollup}}}


def _selected_fields(query: str, parent: str) -> set[str] | None:
    """Field names selected directly (depth 1) inside ``parent``'s block."""
    match = re.search(rf"(?<![\w:]){re.escape(parent)}\b\s*(?:\([^)]*\))?\s*\{{", query)
    if match is None:
        return None
    fields: set[str] = set()
    depth = 1
    parens = 0
    i = match.end()
    while i < len(query) and depth:
        ch = query[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "(":
            parens += 1
        elif ch == ")":
            parens -= 1
        elif depth == 1 and parens == 0 and (ch.isalpha() or ch == "_"):
            j = i + 1
            while j < len(query) and (query[j].isalnum() or query[j] == "_"):
                j += 1
            name = query[i:j]
            k = j
            while k < len(query) and query[k].isspace():
                k += 1
            if k < len(query) and query[k] == ":":  # alias: real field follows
                i = k + 1
                continue
            if name != "on":
                fields.add(name)
            i = j
            continue
        i += 1
    return fields


def _filter_answer(answer: dict[str, Any], query: str) -> dict[str, Any]:
    result = copy.deepcopy(answer)
    contexts_fields = _selected_fields(query, "contexts")
    commit_fields = _selected_fields(query, "commit")

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if contexts_fields is not None and isinstance(node.get("contexts"), dict):
                node["contexts"] = {
                    k: v for k, v in node["contexts"].items() if k in contexts_fields
                }
            for key, value in list(node.items()):
                if (
                    key == "commit"
                    and isinstance(value, dict)
                    and "statusCheckRollup" in value
                ):
                    if commit_fields is not None:
                        for stale in list(value):
                            if stale not in commit_fields:
                                del value[stale]
                    walk(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(result)
    return result


class _Recorded:
    """Answers the first read, then each later page by cursor."""

    def __init__(self, first: dict[str, Any], later: dict[str, Any]) -> None:
        self.first = first
        self.later = later
        self.asked: list[dict[str, object]] = []

    def __call__(
        self, query: str, variables: dict[str, object], **_: object
    ) -> dict[str, Any]:
        if "oid" not in variables:
            return _filter_answer(self.first, query)
        self.asked.append(variables)
        answer = self.later[str(variables["after"])]
        if isinstance(answer, Exception):
            raise answer
        return _filter_answer(answer, query)


# A head whose later page is missing, withheld, unfollowable or short.
_PARTIAL = {
    "short_of_total": (_page(_FIRST, 101), {}),
    "no_total": ({"nodes": _FIRST}, {}),
    "next_page_without_cursor": (
        {
            "totalCount": 100,
            "pageInfo": {"hasNextPage": True, "endCursor": None},
            "nodes": _FIRST,
        },
        {},
    ),
    "later_commit_has_no_rollup": (_page(_FIRST, 101, "c1"), {"c1": _later(None)}),
    "cursor_repeats": (
        _page(_FIRST, 101, "c1"),
        {"c1": _later(_page([_check(100)], 102, "c1"))},
    ),
}


def _open_prs(connection: dict[str, Any]) -> dict[str, Any]:
    return {
        "repository": {
            "pullRequests": {
                "nodes": [
                    {
                        "number": 7,
                        "statusCheckRollup": {
                            "nodes": [{"commit": _commit(connection)}]
                        },
                    }
                ],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            }
        }
    }


def _read_open_pr(monkeypatch: pytest.MonkeyPatch, fake: _Recorded) -> dict[str, Any]:
    monkeypatch.setattr(github_api, "graphql", fake)
    (pr,) = github_api.GitHubHttpTransport("not-a-real-token").fetch_open_prs(
        "example/example"
    )
    return pr


def test_open_prs_take_every_context_of_the_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Recorded(
        _open_prs(_page(_FIRST, 101, "c1")), {"c1": _later(_page(_SECOND, 101))}
    )

    pr = _read_open_pr(monkeypatch, fake)

    assert len(pr["statusCheckRollup"]) == 101
    assert _required_check_state(pr) == (False, True, False)
    assert pr["rollupUnread"] == 0
    assert [v["oid"] for v in fake.asked] == [_HEAD]


@pytest.mark.parametrize("case", sorted(_PARTIAL))
def test_open_prs_never_read_a_partial_list_as_green(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    first, later = _PARTIAL[case]

    pr = _read_open_pr(monkeypatch, _Recorded(_open_prs(first), later))

    assert pr["rollupUnread"] > 0
    assert _required_check_state(pr) == (False, False, True)


def test_open_prs_fail_when_a_later_page_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Recorded(
        _open_prs(_page(_FIRST, 101, "c1")),
        {"c1": github_api.GitHubApiError("boom")},
    )

    with pytest.raises(github_api.GitHubApiError, match="boom"):
        _read_open_pr(monkeypatch, fake)


def _adapter(
    monkeypatch: pytest.MonkeyPatch, fake: _Recorded
) -> tuple[adapter_module.GitHubCliAdapter, list[str]]:
    reruns: list[str] = []

    async def _token_async() -> str:
        return "not-a-real-token"

    monkeypatch.setattr(adapter_module, "graphql", fake)
    monkeypatch.setattr(
        adapter_module, "_resolve_github_token", lambda: "not-a-real-token"
    )
    monkeypatch.setattr(adapter_module, "_resolve_github_token_async", _token_async)
    monkeypatch.setattr(
        adapter_module,
        "rest_no_content",
        lambda _method, path, **_: reruns.append(path),
    )
    return adapter_module.GitHubCliAdapter(), reruns


def _pr_status(connection: dict[str, Any]) -> dict[str, Any]:
    return {
        "repository": {
            "pullRequest": {"commits": {"nodes": [{"commit": _commit(connection)}]}}
        }
    }


async def test_rerun_reaches_a_failure_past_the_first_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Recorded(
        _pr_status(_page(_FIRST, 101, "c1")), {"c1": _later(_page(_SECOND, 101))}
    )
    adapter, reruns = _adapter(monkeypatch, fake)

    result = await adapter.rerun_failed_checks("example/example", 7)

    assert reruns == [_FAILED_RUN_PATH]
    assert "rerequested 1 failed run(s)" in result
    assert [v["oid"] for v in fake.asked] == [_HEAD]


@pytest.mark.parametrize("case", sorted(_PARTIAL))
async def test_rerun_answers_incomplete_on_a_partial_list(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    first, later = _PARTIAL[case]
    adapter, reruns = _adapter(monkeypatch, _Recorded(_pr_status(first), later))

    with pytest.raises(RuntimeError, match="incomplete"):
        await adapter.rerun_failed_checks("example/example", 7)

    assert reruns == []


def test_open_prs_single_page_with_total_is_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pr = _read_open_pr(
        monkeypatch,
        _Recorded(_open_prs(_page([_check(i) for i in range(3)], 3)), {}),
    )

    assert pr["rollupUnread"] == 0
    assert len(pr["statusCheckRollup"]) == 3


async def test_rerun_single_page_with_total_is_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, reruns = _adapter(
        monkeypatch,
        _Recorded(
            _pr_status(_page([_check(0, "FAILURE", run=999), _check(1), _check(2)], 3)),
            {},
        ),
    )

    result = await adapter.rerun_failed_checks("example/example", 7)

    assert reruns == [_FAILED_RUN_PATH]
    assert "rerequested 1 failed run(s)" in result
