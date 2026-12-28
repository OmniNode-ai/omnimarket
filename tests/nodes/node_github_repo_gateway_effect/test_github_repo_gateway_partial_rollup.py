# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ci_checks and pr_status never answer green from a partial rollup (OMN-20912).

The recorded rollup holds more than 100 status check contexts and its only
failure sits past the first page. GitHub serves 100 per page, so a reader that
stops at the first page sees passes only.

The fake stands in for the ``graphql`` helper and pages by the ``after``
variable, as GitHub does. Provenance: the response shape follows GitHub's
documented GraphQL schema; it is not captured from a live call.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from omnimarket.github_api import GitHubApiError
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.github_landing.model_transport_error import GitHubTransportError
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
)
from omnimarket.nodes.node_github_repo_gateway_effect import transport as gateway
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch

_REPO = "OmniNode-ai/omnimarket"
_HEAD = "4ceedeafeb4040c987883d96c20e745ad5eed6e1"
_PAGE = 100
_FAILING_INDEX = 130

_OPERATIONS = [
    EnumGithubGatewayOperation.CI_CHECKS,
    EnumGithubGatewayOperation.PR_STATUS,
]


def _check_run(index: int, conclusion: str = "SUCCESS") -> dict[str, Any]:
    return {
        "__typename": "CheckRun",
        "name": f"check-{index}",
        "status": "COMPLETED",
        "conclusion": conclusion,
    }


def _rollup(count: int, *, failing: int | None = None) -> list[dict[str, Any]]:
    return [
        _check_run(i, "FAILURE" if i == failing else "SUCCESS") for i in range(count)
    ]


@dataclass
class _PagedGraphql:
    """Serve ``rows`` 100 at a time, claiming ``total`` of them.

    A later page asked for on any commit but the head gets another commit's
    all-passing contexts, as a head that moved between pages would give.
    """

    rows: list[dict[str, Any] | None]
    total: int | None
    serve_later_pages: bool = True
    later_page_error: Exception | None = None
    cursors: list[str | None] = field(default_factory=list)

    def __call__(
        self, query: str, variables: dict[str, object], *, token: str
    ) -> dict[str, Any]:
        after = variables.get("after")
        start = int(str(after)) if after is not None else 0
        self.cursors.append(None if after is None else str(after))
        rows = self.rows
        if after is not None:
            if self.later_page_error is not None:
                raise self.later_page_error
            if variables.get("oid") != _HEAD:
                rows = list(_rollup(len(self.rows)))
        nodes = rows[start : start + _PAGE]
        end = start + len(nodes)
        contexts: dict[str, Any] = {
            "nodes": nodes,
            "pageInfo": {
                "hasNextPage": end < len(self.rows),
                "endCursor": str(end),
            },
        }
        if self.total is not None:
            contexts["totalCount"] = self.total
        rollup = {"state": "FAILURE", "contexts": contexts}
        if after is not None:
            if not self.serve_later_pages:
                return {"repository": {"object": None}}
            return {"repository": {"object": {"statusCheckRollup": rollup}}}
        commit = {"oid": _HEAD, "statusCheckRollup": rollup}
        return {
            "repository": {
                "pullRequest": {
                    "number": 7,
                    "mergeStateStatus": "CLEAN",
                    "commits": {"nodes": [{"commit": commit}]},
                }
            }
        }


def _read(
    monkeypatch: pytest.MonkeyPatch,
    fake: _PagedGraphql,
    operation: EnumGithubGatewayOperation,
) -> Any:
    monkeypatch.setattr(gateway, "graphql", fake)
    request = ModelGithubGatewayRequest(operation=operation, repo=_REPO, pr_number=7)
    return dispatch(request, gateway.RealGitHubReadTransport("not-a-real-token"))


@pytest.mark.unit
@pytest.mark.parametrize("operation", _OPERATIONS)
def test_partial_rollup_failure_past_first_page_is_red(
    monkeypatch: pytest.MonkeyPatch, operation: EnumGithubGatewayOperation
) -> None:
    fake = _PagedGraphql(rows=list(_rollup(150, failing=_FAILING_INDEX)), total=150)

    result = _read(monkeypatch, fake, operation)

    assert result.overall == "red"
    assert result.failing_contexts == [f"check-{_FAILING_INDEX}"]
    assert fake.cursors == [None, "100"]


@pytest.mark.unit
@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize(
    ("status", "conclusion", "expected"),
    [
        pytest.param("COMPLETED", "FAILURE", "red", id="later-red"),
        pytest.param("IN_PROGRESS", None, "pending", id="later-pending"),
    ],
)
def test_partial_rollup_one_later_check_after_100_passes_is_not_green(
    monkeypatch: pytest.MonkeyPatch,
    operation: EnumGithubGatewayOperation,
    status: str,
    conclusion: str | None,
    expected: str,
) -> None:
    later = {**_check_run(_PAGE), "status": status, "conclusion": conclusion}
    fake = _PagedGraphql(rows=[*_rollup(_PAGE), later], total=_PAGE + 1)

    result = _read(monkeypatch, fake, operation)

    assert result.overall == expected


@pytest.mark.unit
def test_partial_rollup_every_page_is_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _PagedGraphql(rows=list(_rollup(250)), total=250)

    result = _read(monkeypatch, fake, EnumGithubGatewayOperation.CI_CHECKS)

    assert (result.overall, result.total, result.passed) == ("green", 250, 250)
    assert fake.cursors == [None, "100", "200"]


@pytest.mark.unit
@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize(
    "fake",
    [
        pytest.param(
            _PagedGraphql(rows=list(_rollup(100)), total=150), id="pages-end-short"
        ),
        pytest.param(
            _PagedGraphql(rows=list(_rollup(150)), total=150, serve_later_pages=False),
            id="later-page-gone",
        ),
        pytest.param(
            _PagedGraphql(rows=list(_rollup(40)), total=None), id="no-total-count"
        ),
        pytest.param(
            _PagedGraphql(rows=[*_rollup(40), None], total=41), id="unreadable-row"
        ),
        pytest.param(_PagedGraphql(rows=[], total=12), id="no-rows-at-all"),
        pytest.param(
            _PagedGraphql(rows=list(_rollup(150)), total=100, serve_later_pages=False),
            id="total-reached-further-page-unread",
        ),
    ],
)
def test_partial_rollup_with_fewer_rows_than_total_is_unread(
    monkeypatch: pytest.MonkeyPatch,
    fake: _PagedGraphql,
    operation: EnumGithubGatewayOperation,
) -> None:
    result = _read(monkeypatch, fake, operation)

    assert result.overall == "unread"
    if operation is EnumGithubGatewayOperation.PR_STATUS:
        assert result.blocked is True
    else:
        # A caller reading only the counts must not see "no checks" or all passed.
        assert result.total > 0
        assert result.pending > 0
        assert result.total == result.passed + result.failed + result.pending


@pytest.mark.unit
@pytest.mark.parametrize("operation", _OPERATIONS)
def test_partial_rollup_later_page_error_is_an_error_not_an_answer(
    monkeypatch: pytest.MonkeyPatch, operation: EnumGithubGatewayOperation
) -> None:
    fake = _PagedGraphql(
        rows=list(_rollup(150, failing=_FAILING_INDEX)),
        total=150,
        later_page_error=GitHubApiError("boom"),
    )

    with pytest.raises(GitHubTransportError, match="boom"):
        _read(monkeypatch, fake, operation)


@pytest.mark.unit
def test_partial_rollup_stops_at_the_page_guard_as_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gateway,
        "load_packaged_contract_section",
        lambda _node, _section: {"max_context_pages": 2},
    )
    fake = _PagedGraphql(rows=list(_rollup(350)), total=350)

    result = _read(monkeypatch, fake, EnumGithubGatewayOperation.CI_CHECKS)

    assert result.overall == "unread"
    assert fake.cursors == [None, "100"]


@pytest.mark.unit
def test_partial_rollup_without_a_declared_page_guard_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        gateway, "load_packaged_contract_section", lambda _node, _section: {}
    )
    fake = _PagedGraphql(rows=list(_rollup(150)), total=150)

    with pytest.raises(KeyError, match="max_context_pages"):
        _read(monkeypatch, fake, EnumGithubGatewayOperation.CI_CHECKS)


@pytest.mark.unit
def test_partial_rollup_node_contract_declares_the_page_guard() -> None:
    section = load_packaged_contract_section(
        "node_github_repo_gateway_effect", "check_rollup"
    )

    assert section == {"max_context_pages": 50}
