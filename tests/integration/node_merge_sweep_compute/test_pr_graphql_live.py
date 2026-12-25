# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Live GitHub GraphQL integration test for node_merge_sweep_compute.

Guards against regressions of OMN-9563: inline fragments on
StatusCheckRollupContext must be spread INSIDE nodes{}, not directly
into the StatusCheckRollupContextConnection.
"""

from __future__ import annotations

import os

import pytest

from omnimarket.models.github_landing.model_transport_error import GitHubTransportError
from omnimarket.nodes.node_merge_sweep_compute.adapter_github_http import (
    GitHubHttpClient,
)

_SKIP_REASON = (
    "requires GITHUB_TOKEN env var "
    "(export GITHUB_TOKEN=$(gh auth token) before running)"
)


@pytest.fixture(scope="module")
def github_client() -> GitHubHttpClient:
    # OMN-12856: token is now passed explicitly — no raw GH_PAT env read.
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        pytest.skip(_SKIP_REASON)
    return GitHubHttpClient(token)


@pytest.mark.integration
def test_fetch_open_prs_does_not_raise_cannot_spread_fragment(
    github_client: GitHubHttpClient,
) -> None:
    """Regression: pre-fix this raised GitHubTransportError with cannotSpreadFragment."""
    try:
        prs = github_client.fetch_open_prs("OmniNode-ai/omnibase_core")
    except GitHubTransportError as exc:  # pragma: no cover - regression guard
        pytest.fail(f"Live GraphQL call raised: {exc}")
    assert isinstance(prs, list)


@pytest.mark.integration
def test_status_check_rollup_is_normalized_list_of_dicts(
    github_client: GitHubHttpClient,
) -> None:
    prs = github_client.fetch_open_prs("OmniNode-ai/omnibase_core")
    if not prs:
        pytest.skip("no open PRs on omnibase_core; cannot assert rollup shape")

    for pr in prs:
        rollup = pr.get("statusCheckRollup")
        assert isinstance(rollup, list), (
            f"PR #{pr.get('number')} statusCheckRollup not normalized to list: "
            f"got {type(rollup).__name__}"
        )
        for ctx in rollup:
            assert isinstance(ctx, dict)
            assert "conclusion" in ctx
            assert ctx.get("isRequired") is True
            # Either CheckRun (has name) or StatusContext (has context)
            assert ("name" in ctx) or ("context" in ctx)


@pytest.mark.integration
def test_at_least_one_pr_has_populated_rollup(
    github_client: GitHubHttpClient,
) -> None:
    """Sanity check that the query actually returns check data, not empty lists."""
    prs = github_client.fetch_open_prs("OmniNode-ai/omnibase_core")
    if not prs:
        pytest.skip("no open PRs on omnibase_core")

    offending: list[int] = []
    for pr in prs:
        result = github_client._rest_get(
            f"/repos/OmniNode-ai/omnibase_core/commits/{pr['headRefOid']}/check-runs?per_page=1"
        )
        if result is None:
            pytest.fail(f"REST check-runs lookup for PR #{pr['number']} returned None")
        if result["total_count"] > 0 and not pr.get("statusCheckRollup", []):
            offending.append(pr["number"])

    assert offending == [], (
        f"Open PRs with check runs but empty statusCheckRollup: {offending}"
    )


class _RecordedClient:
    """Answers the two reads the rollup sanity check makes, with no network."""

    def __init__(self, rollup: list[dict[str, str]], check_runs: int) -> None:
        self._rollup = rollup
        self._check_runs = check_runs

    def fetch_open_prs(self, repo: str) -> list[dict[str, object]]:
        return [
            {"number": 1, "headRefOid": "a" * 40, "statusCheckRollup": self._rollup}
        ]

    def _rest_get(self, path: str) -> dict[str, object]:
        return {"total_count": self._check_runs}


def test_rollup_check_accepts_an_open_head_with_no_check_runs() -> None:
    """An open set whose heads ran no checks holds no rollup to read."""
    test_at_least_one_pr_has_populated_rollup(_RecordedClient([], check_runs=0))


def test_rollup_check_refuses_a_lost_rollup() -> None:
    """A head with check runs and an empty rollup is a query regression."""
    with pytest.raises(AssertionError):
        test_at_least_one_pr_has_populated_rollup(_RecordedClient([], check_runs=3))
