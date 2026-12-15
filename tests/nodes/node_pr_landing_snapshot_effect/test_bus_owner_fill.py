# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The snapshot step fills ModelLandingFacts.bus_owners from the claim projection (OMN-20730, plan slice S5b).

Golden: a live owner claim row in the pr_lifecycle_ledger_entries projection for a PR of the tick lands
in the recorded facts' bus_owners, and decide_landing then sends no worker to that PR.
Error: an unreadable claim projection ends the tick in the typed failed event, never in facts that
read as "no owner".
Failing control: an expired claim and a decision row own nothing; a source that is not wired leaves
bus_owners empty and the worker dispatch unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.ci_red_triage import ci_red_owner_run_id
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingBusOwner,
    ModelLandingFacts,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_pr_landing_snapshot import (
    HandlerPrLandingSnapshot,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_errors import (
    SnapshotSourceError,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
    InMemoryLandingBusOwnerSource,
    InMemoryLandingSnapshotPublisher,
    InMemoryLandingTickRecorder,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_sources import (
    ProjectionLandingBusOwnerSource,
    UnboundLandingBusOwnerSource,
    build_bus_owner_source,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_landing_snapshot import (
    EnumSnapshotFailureReason,
    EnumSnapshotStatus,
    ModelLandingSnapshotRequest,
    ModelLandingSnapshotResult,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay import (
    ModelSnapshotOverlay,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.protocols.protocol_landing_snapshot import (
    ProtocolLandingBusOwnerSource,
)
from omnimarket.projection.pr_ledger_projection import PR_LEDGER_PROJECTION_TABLE
from omnimarket.protocols.protocol_projection_database_sync import (
    ProtocolProjectionDatabaseSync,
)
from tests.nodes.node_pr_landing_snapshot_effect.snapshot_inputs import (
    FIRST,
    FIXED_ID,
    facts_source,
    overlay,
    scenario_facts,
    write_source,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
KEY = "cause:OmniNode-ai/omniclaude:0123456789ab"


def _claim(repo: str, number: int, **fields: object) -> dict[str, object]:
    return {
        "repo": repo,
        "pr_number": number,
        "evidence": f"claim=owner owner_key={KEY} run_id={ci_red_owner_run_id(KEY)} decision_key=d",
        "next_check_at": NOW + timedelta(minutes=5),
        **fields,
    }


class FakeLedgerDatabase(ProtocolProjectionDatabaseSync):
    """Answers ``query`` over a fixed row list, by the equality filters given."""

    def __init__(self, rows: list[dict[str, object]], *, fail: bool = False) -> None:
        self._rows = rows
        self._fail = fail
        self.queries: list[dict[str, object]] = []

    def upsert(self, table: str, conflict_key: str, row: dict[str, object]) -> bool:
        raise NotImplementedError("the snapshot step only reads the claim projection")

    def query(
        self,
        table: str,
        filters: dict[str, object] | None = None,
        *,
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, object]]:
        assert table == PR_LEDGER_PROJECTION_TABLE
        if self._fail:
            raise ConnectionError("projection down")
        self.queries.append(dict(filters or {}))
        return [
            r
            for r in self._rows
            if all(r.get(k) == v for k, v in (filters or {}).items())
        ]


def _first_pr() -> tuple[str, int]:
    pr = scenario_facts(FIRST).prs[0].pr
    repo, _, number = pr.partition("#")
    return repo, int(number)


def _handle(
    source: ProtocolLandingBusOwnerSource | None,
) -> ModelLandingSnapshotResult:
    handler = HandlerPrLandingSnapshot(
        overlay=overlay(),
        facts_source=facts_source(),
        write_source=write_source(),
        recorder=InMemoryLandingTickRecorder(),
        publisher=InMemoryLandingSnapshotPublisher(),
        bus_owner_source=source,
    )
    return handler.handle(
        ModelLandingSnapshotRequest(correlation_id=FIXED_ID, tick=FIRST)
    )


def test_a_live_claim_row_fills_bus_owners_in_the_recorded_facts() -> None:
    repo, number = _first_pr()
    db = FakeLedgerDatabase([_claim(repo, number)])
    result = _handle(ProjectionLandingBusOwnerSource(db, now=lambda: NOW))
    assert result.status is EnumSnapshotStatus.RECORDED
    assert result.record is not None
    assert result.record.facts.bus_owners == (
        ModelLandingBusOwner(repo=repo, pr_number=number, owner_key=KEY),
    )
    assert {q["pr_number"] for q in db.queries} >= {number}


def test_an_expired_claim_and_a_decision_row_own_nothing() -> None:
    repo, number = _first_pr()
    db = FakeLedgerDatabase(
        [
            _claim(repo, number, next_check_at=NOW - timedelta(seconds=1)),
            _claim(repo, number, evidence="decision=x start=withheld"),
        ]
    )
    result = _handle(ProjectionLandingBusOwnerSource(db, now=lambda: NOW))
    assert result.record is not None
    assert result.record.facts.bus_owners == ()


def test_an_unwired_source_leaves_bus_owners_empty() -> None:
    result = _handle(None)
    assert result.record is not None
    assert result.record.facts.bus_owners == ()


def _overlay_with_dsn_env(name: str | None) -> ModelSnapshotOverlay:
    return ModelSnapshotOverlay(
        backend="inmemory",
        record_topic="t",
        failed_topic="f",
        floor_piece=9,
        bus_owner_dsn_env=name,
    )


def test_the_builder_reads_the_dsn_variable_from_the_injected_env_only() -> None:
    assert build_bus_owner_source(_overlay_with_dsn_env(None), env={}) is None
    unbound = build_bus_owner_source(_overlay_with_dsn_env("CLAIMS_DSN"), env={})
    assert isinstance(unbound, UnboundLandingBusOwnerSource)
    with pytest.raises(SnapshotSourceError, match="CLAIMS_DSN unset"):
        unbound.read_bus_owners((("OmniNode-ai/omnimarket", 1),))


def test_an_unreadable_projection_fails_the_tick_never_reads_as_no_owner() -> None:
    db = FakeLedgerDatabase([], fail=True)
    result = _handle(ProjectionLandingBusOwnerSource(db, now=lambda: NOW))
    assert result.status is EnumSnapshotStatus.FAILED
    assert result.failure_reason is EnumSnapshotFailureReason.BUS_OWNERS_UNREAD
    assert result.record is None


def test_an_unreadable_lease_fails_the_tick() -> None:
    repo, number = _first_pr()
    db = FakeLedgerDatabase([_claim(repo, number, next_check_at="2026-12-13T12:05:00")])
    with pytest.raises(SnapshotSourceError):
        ProjectionLandingBusOwnerSource(db, now=lambda: NOW).read_bus_owners(
            ((repo, number),)
        )


def test_the_in_memory_source_returns_what_it_was_given() -> None:
    owner = ModelLandingBusOwner(repo="OmniNode-ai/x", pr_number=3, owner_key=KEY)
    assert InMemoryLandingBusOwnerSource((owner,)).read_bus_owners(()) == (owner,)


def _red_pr_facts() -> ModelLandingFacts:
    return ModelLandingFacts.model_validate(
        {
            "tick": FIRST,
            "observed_at": "2026-12-13T12:00:00Z",
            "prs": [
                {
                    "pr": "OmniNode-ai/omniclaude#4821",
                    "head_sha": "97470fc26d92917d414ce80c5f679faeed9f721b",
                    "state": "open",
                    "ci": "red",
                    "red_class": "product",
                    "red_checks": ["Tests Gate", "CI Summary"],
                    "merge_state": "blocked",
                    "lacks_base_head": False,
                    "suspensions": [],
                    "collaborator": False,
                    "created_at": "2026-12-13T10:00:00Z",
                }
            ],
            "state": {"last_tick": 0},
        }
    )


def _dispatches_after_snapshot(rows: list[dict[str, object]]) -> list[str]:
    from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
        decide_landing,
    )
    from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
        EnumLandingActionKind,
    )
    from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
        InMemoryLandingFactsSource,
        InMemoryLandingWriteFactsSource,
    )

    handler = HandlerPrLandingSnapshot(
        overlay=overlay(),
        facts_source=InMemoryLandingFactsSource({FIRST: _red_pr_facts()}),
        write_source=InMemoryLandingWriteFactsSource(()),
        recorder=InMemoryLandingTickRecorder(),
        publisher=InMemoryLandingSnapshotPublisher(),
        bus_owner_source=ProjectionLandingBusOwnerSource(
            FakeLedgerDatabase(rows),
            now=lambda: NOW,
        ),
    )
    result = handler.handle(
        ModelLandingSnapshotRequest(correlation_id=FIXED_ID, tick=FIRST)
    )
    assert result.record is not None
    decision = decide_landing(result.record.facts)
    return [
        a.subject
        for a in decision.actions
        if a.kind is EnumLandingActionKind.DISPATCH_WORKER
    ]


def test_chain_a_claimed_red_pr_gets_no_worker_from_the_recorded_facts() -> None:
    assert _dispatches_after_snapshot([_claim("OmniNode-ai/omniclaude", 4821)]) == []


def test_chain_control_without_a_claim_the_red_pr_gets_its_worker() -> None:
    assert _dispatches_after_snapshot([]) == ["OmniNode-ai/omniclaude#4821"]
