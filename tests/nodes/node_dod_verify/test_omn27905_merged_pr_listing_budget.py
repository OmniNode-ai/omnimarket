# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-PR listing of a hosted dod-verify-start stays inside its budget (OMN-27905).

On the dev runtime the consumer group of ``dod-verify-start`` committed one record
per 10 minutes (lag 752 on 2026-12-18). The records that hit the 600 s dispatch
deadline were for OMN-17427, a ticket with 565 merged pull requests. Listing them
reads each one through the gateway (0.96 s a read, measured in the runtime
container: 560 reads filled the 540 s budget), one after another, with nothing that stops the loop when the
declared 540 s budget is spent and nothing that keeps a read for the next record.
Each record therefore re-read the same PRs and ran into the deadline.

The data here is recorded, not invented: the record payload, the per-repository
counts of merged PRs and the per-read time are in the fixture. The clock is a fake one that the
fake gateway advances by the recorded read time, so the test runs in milliseconds.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.scm.handler_gateway_read_client import (
    HandlerGatewayReadClient,
)
from omnimarket.models.model_github_gateway_io import (
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_dod_verify.handlers.dod_evidence_local_source import (
    DodEvidenceLocalSource,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_evidence_github_effect import (
    HandlerDodEvidenceGithubEffect,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_evidence_github_lookup import (
    EnumDodEvidenceGithubOperation,
    ModelDodEvidenceGithubLookupCommand,
)
from omnimarket.nodes.node_dod_verify.services import dispatch_budget as budget_module
from omnimarket.nodes.node_dod_verify.services import merged_pr_facts
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DISPATCH_BUDGET_MARKER,
    DispatchBudget,
)

pytestmark = pytest.mark.unit

_FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "omn27905_dod_verify_start_omn17427_recorded_2026_12_18.json"
)
_RECORDED: dict[str, Any] = json.loads(_FIXTURE.read_text(encoding="utf-8"))
_TICKET: str = _RECORDED["record_payload"]["ticket_id"]
_PER_REPO: dict[str, int] = _RECORDED["merged_prs_per_repo"]
_READ_S: float = _RECORDED["measured_gateway_read_seconds_per_pr"]
_BUDGET_S: float = _RECORDED["declared_start_budget_seconds"]
_TOTAL_PRS = sum(_PER_REPO.values())


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _LocalSource:
    """The local source of a runtime whose watcher state no longer holds these PRs.

    ``pr_view`` answers what the clone knows: merged, with a squash commit, and no
    head or merge time. That is incomplete, so every PR goes to the gateway.
    """

    def contract_repositories(self, ticket_id: str) -> list[str]:
        return sorted(_PER_REPO)

    def merged_pr_candidates(
        self, repo: str, ticket_id: str, ticket_pattern: re.Pattern[str]
    ) -> list[dict[str, Any]]:
        return [
            {"number": n, "title": f"{ticket_id} change ({n})", "headRefName": ""}
            for n in range(1, _PER_REPO[repo] + 1)
        ]

    def pr_view(self, repo: str, number: int) -> dict[str, Any]:
        return {
            "state": "MERGED",
            "mergedAt": None,
            "headRefName": "",
            "baseRefName": "main",
            "headRefOid": "",
            "mergeCommit": {"oid": "c" * 40},
        }


class _Gateway:
    """The gateway of the runtime: one read costs the recorded 0.96 s."""

    def __init__(self, clock: _Clock) -> None:
        self._clock = clock
        self.reads: list[tuple[str, int]] = []

    def read(self, request: ModelGithubGatewayRequest) -> ModelMergedPrResult:
        assert request.repo is not None
        assert request.pr_number is not None
        self._clock.now += _READ_S
        self.reads.append((request.repo, request.pr_number))
        return ModelMergedPrResult(
            repo=request.repo,
            pr_number=request.pr_number,
            state="MERGED",
            merged=True,
            head_sha="a" * 40,
            head_ref="feature",
            base_ref="main",
            merge_commit_sha="c" * 40,
            merged_at="2026-12-17T05:00:00Z",
        )


@pytest.fixture(autouse=True)
def _empty_merged_pr_fact_cache() -> Iterator[None]:
    merged_pr_facts._KEPT.clear()
    yield
    merged_pr_facts._KEPT.clear()


def _list_under_budget(clock: _Clock, gateway: _Gateway) -> Any:
    """One dispatch: a fresh 540 s budget on the fake clock, then the listing."""
    handler = HandlerDodEvidenceGithubEffect(
        local_source=cast("DodEvidenceLocalSource", _LocalSource()),
        gateway=cast("HandlerGatewayReadClient", gateway),
    )
    token = budget_module._ACTIVE.set(DispatchBudget(_BUDGET_S, clock=clock))
    try:
        return handler._dispatch(
            ModelDodEvidenceGithubLookupCommand(
                operation=EnumDodEvidenceGithubOperation.LIST_CONTRACT_REPO_MERGED_PRS,
                ticket_id=_TICKET,
            )
        )
    finally:
        budget_module._ACTIVE.reset(token)


def test_the_recorded_ticket_needs_more_reads_than_one_budget_allows() -> None:
    """The premise: the recorded counts cannot be read in one 540 s dispatch."""
    assert _TOTAL_PRS * _READ_S > _BUDGET_S


def test_listing_stops_when_the_dispatch_budget_is_spent() -> None:
    clock = _Clock()
    gateway = _Gateway(clock)

    result = _list_under_budget(clock, gateway)

    assert result.resolved is False
    assert DISPATCH_BUDGET_MARKER in (result.detail or "")
    assert 0 < len(gateway.reads) <= int(_BUDGET_S / _READ_S) + 1
    assert clock.now <= _BUDGET_S + _READ_S


def test_a_second_dispatch_reads_only_the_pull_requests_the_first_did_not() -> None:
    first_clock = _Clock()
    first_gateway = _Gateway(first_clock)
    first = _list_under_budget(first_clock, first_gateway)
    assert first.resolved is False

    second_clock = _Clock()
    second_gateway = _Gateway(second_clock)
    second = _list_under_budget(second_clock, second_gateway)

    assert second.resolved is True
    assert len(second.merged_prs) == _TOTAL_PRS
    assert set(first_gateway.reads).isdisjoint(second_gateway.reads)
    assert len(first_gateway.reads) + len(second_gateway.reads) == _TOTAL_PRS
    assert second_clock.now <= _BUDGET_S


def test_a_warm_listing_makes_no_gateway_read() -> None:
    for _ in range(2):
        clock = _Clock()
        _list_under_budget(clock, _Gateway(clock))

    clock = _Clock()
    gateway = _Gateway(clock)
    warm = _list_under_budget(clock, gateway)

    assert warm.resolved is True
    assert gateway.reads == []
    assert clock.now == 0.0
