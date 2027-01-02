# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick orchestrator compares each controller tick once on a host (OMN-23757)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.models.landing_controller_carry import decisions_of
from omnimarket.models.landing_tick_record import ModelLandingTickRecord
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_controller_tick_ledger import (
    HandlerControllerTickLedger,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_pr_landing_snapshot import (
    carry_controller_state,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.handler_pr_landing_tick_orchestrator import (
    HandlerPrLandingTickOrchestrator,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_ports import (
    InMemoryTickPublisher,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_sources import (
    RedpandaSnapshotSource,
    run_snapshots,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_orchestrator import (
    EnumTickMode,
    EnumTickStatus,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_overlay import (
    ModelTickOrchestratorOverlay,
)
from tests.nodes.node_pr_landing_snapshot_effect.controller_inputs import (
    CONTROLLER_TICK,
    NODE_TICK,
    REPO,
    T,
    carry,
    node_facts_bare,
)

pytestmark = pytest.mark.unit


def _record(node_tick: int, controller_tick: int = CONTROLLER_TICK) -> str:
    """A tick record as a snapshot pass publishes it; every call has its own correlation id."""
    decisions = decisions_of(carry())
    if controller_tick != CONTROLLER_TICK:
        decisions = decisions.model_copy(
            update={
                "controller_tick": controller_tick,
                "observed_at": T + timedelta(minutes=controller_tick),
            }
        )
    return ModelLandingTickRecord(
        correlation_id=uuid4(),
        tick=node_tick,
        facts=carry_controller_state(node_facts_bare(), carry()).model_copy(
            update={"tick": node_tick}
        ),
        provenance="test",
        controller=decisions,
    ).model_dump_json()


class _Reader:
    def __init__(self, *records: str) -> None:
        self._records = list(records)

    def read(self, max_records: int, timeout_s: float) -> list[str]:
        del timeout_s
        return self._records[:max_records]


def _run(
    ledger_path: Path, publisher: InMemoryTickPublisher, *records: str
) -> tuple[list[int | None], list[tuple[int, str]]]:
    """One pass as a new process makes it: new handlers over the same ledger file.

    Returns the controller ticks compared and the (position, reason) of each record skipped.
    """
    handler = HandlerPrLandingTickOrchestrator(
        publisher=publisher,
        cutover_repository=REPO,
        tick_ledger=HandlerControllerTickLedger(),
        overlay=ModelTickOrchestratorOverlay.model_validate(
            {
                "backend": "inmemory",
                "act_enabled": False,
                "max_snapshots": 20,
                "floor_piece": 9,
                "compared_ticks_journal": str(ledger_path),
            }
        ),
    )
    source = RedpandaSnapshotSource(
        _Reader(*records), max_snapshots=20, poll_timeout_s=1.0
    )
    results = run_snapshots(handler, source, EnumTickMode.OBSERVE)
    line = handler.pass_line(results, (), None, T)
    return (
        [r.controller_tick for r in results if r.status is EnumTickStatus.COMPARED],
        [(row["position"], row["reason"]) for row in line["skipped"]],
    )


def test_a_repeated_record_in_one_pass_is_compared_once(tmp_path: Path) -> None:
    publisher = InMemoryTickPublisher()

    compared, duplicates = _run(
        tmp_path / "compared.jsonl",
        publisher,
        _record(NODE_TICK),
        _record(NODE_TICK + 1),
    )

    assert compared == [CONTROLLER_TICK]
    assert len(publisher.published) == 1
    assert duplicates == [(1, "duplicate_controller_tick")]


def test_a_record_repeated_in_a_later_pass_is_skipped(tmp_path: Path) -> None:
    publisher = InMemoryTickPublisher()
    ledger = tmp_path / "compared.jsonl"
    _run(ledger, publisher, _record(NODE_TICK))

    compared, duplicates = _run(ledger, publisher, _record(NODE_TICK + 1))

    assert compared == []
    assert len(publisher.published) == 1
    assert duplicates == [(0, "duplicate_controller_tick")]


def test_the_next_controller_tick_is_compared(tmp_path: Path) -> None:
    publisher = InMemoryTickPublisher()
    ledger = tmp_path / "compared.jsonl"
    _run(ledger, publisher, _record(NODE_TICK))

    compared, duplicates = _run(
        ledger, publisher, _record(NODE_TICK + 1, CONTROLLER_TICK + 1)
    )

    assert compared == [CONTROLLER_TICK + 1]
    assert duplicates == []
    assert len(publisher.published) == 2
