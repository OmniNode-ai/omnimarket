# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A TERMINAL of a lane that edited code needs a delegated= cell (OMN-28857).

``delegation=na:<reason>`` does not stand in for it once the row names pushed work. Both doors
are checked through their real entrances: the onex-ledger admission decision and the
work-ledger append effect, in file mode and in bus mode.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from omnimarket.models.work_ledger_append import EnumLedgerAppendMode
from omnimarket.nodes.node_onex_ledger_admission_compute.handlers.handler_onex_ledger_admission import (
    terminal_refusals,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers import LedgerFlipFence
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerFile,
    ModelAppendCommandResult,
)

pytestmark = pytest.mark.unit

PRINCIPAL = "dev-lane-principal"
REQUEST_ID = UUID("5eb94e1d-3ffd-4ff2-8ae4-4f6d4af891f1")
HEAD = "a" * 40
EDITED = [
    "pr=repo#12",
    f"head={HEAD}",
    "squash=1234abc",
    "worktree=kept:omni_worktrees/x/repo:owner",
    "worktree=pinned-removed:omni_worktrees/x/repo@archive",
]


def _row(cells: str, identity: str = "actor=claude:sonnet") -> str:
    return (
        f"2026-11-20T10:00:00Z | TERMINAL | lane=writer-1 | principal={PRINCIPAL} "
        f"| ticket=OMN-1 | {identity} | friction=none | req={REQUEST_ID} | {cells} | done"
    )


def _door(row: str) -> list[str]:
    return terminal_refusals(["append-rows", "rows.txt"], row)


class _Runner:
    def __init__(self) -> None:
        self.calls = 0

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.calls += 1
        return ModelAppendCommandResult(exit_code=0)


class _Seam:
    def __init__(self, mode: str, tmp_path: Path) -> None:
        path = tmp_path / "rows.md"
        path.write_text("", encoding="utf-8")
        self.handler = HandlerWorkLedgerAppendEffect(
            _Runner(),
            LocalLedgerFile(path),
            "ledger",
            writer_principals=(PRINCIPAL,),
            operator_principal="operator",
            fence=LedgerFlipFence(),
            bus_store=InMemoryBusLedgerStore(),
            bus_judge=InMemoryBusLedgerJudge(),
        )
        if mode == "bus":
            assert self.handler.flip_to_bus(drain_timeout_s=5).flipped is True
            assert self.handler.mode is EnumLedgerAppendMode.BUS

    def send(self, row: str) -> ModelWorkLedgerAppendReceipt:
        return self.handler.handle(
            ModelWorkLedgerAppendRequest(
                request_id=REQUEST_ID,
                rows=row,
                requested_by_lane="writer-1",
                requesting_host="lab-host",
                requested_at=datetime.now(UTC),
            ),
            writer_principal=PRINCIPAL,
        )


@pytest.fixture(params=["file", "bus"])
def seam(request: pytest.FixtureRequest, tmp_path: Path) -> _Seam:
    return _Seam(request.param, tmp_path)


def _refused(seam: _Seam, row: str) -> None:
    assert "OMN-28857" in _door(row)[0]
    receipt = seam.send(row)
    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert receipt.exit_code == 65
    assert "OMN-28857" in receipt.message


def _accepted(seam: _Seam, row: str) -> None:
    assert _door(row) == []
    assert seam.send(row).status is EnumWorkLedgerAppendStatus.ACCEPTED


@pytest.mark.parametrize("edited", EDITED)
def test_na_does_not_stand_in_on_a_code_lane(seam: _Seam, edited: str) -> None:
    _refused(seam, _row(f"{edited} | delegation=na:mechanical-rebase"))


@pytest.mark.parametrize("counts", ["lab=1 | runs=r1", "glm=2 | runs=r1,r2"])
def test_bare_engine_counts_do_not_stand_in(seam: _Seam, counts: str) -> None:
    row = _row(f"pr=repo#12 | {counts}")

    assert _door(row)
    assert "OMN-28857" in seam.send(row).message


def test_row_verb_door_refuses_na_on_a_code_lane() -> None:
    argv = ["row", "TERMINAL", "--actor", "claude:sonnet"]
    argv += ["--kv", "pr=repo#12", "--kv", "delegation=na:by-hand"]

    assert "OMN-28857" in terminal_refusals(argv, None)[0]


def test_closed_by_own_lane_is_not_a_waiver(seam: _Seam) -> None:
    _refused(seam, _row("closed-by=writer-1 | pr=repo#12 | delegation=na:by-hand"))


@pytest.mark.parametrize(
    "cells",
    [
        f"pr=repo#12 | head={HEAD} | delegated=2 | runs=r1,r2",
        "pr=repo#12 | delegated=0 delegation_reason=lane-authored:model-failed",
        "pr=repo#12 | delegated=0 delegation_reason=not-attempted:done",
        "delegation=na:verification-run",
        "pr=none | head=none | delegation=na:read-only",
        "delegation=na:read-only | read pr=repo#12",
        "closed-by=resumer-2 | pr=repo#12 | delegation=na:closes-stopped-lane",
        "pr=repo#12 | outcome=ended-unrecorded | delegation=na:terminal-refused-at-replay",
    ],
)
def test_other_rows_are_still_accepted(seam: _Seam, cells: str) -> None:
    _accepted(seam, _row(cells))


@pytest.mark.parametrize("edited", EDITED)
def test_na_is_refused_beside_a_zero_count_on_a_code_lane(
    seam: _Seam, edited: str
) -> None:
    zero = "delegated=0 delegation=na:by-hand delegation_reason=na:by-hand"

    _refused(seam, _row(f"{edited} | {zero}"))


@pytest.mark.parametrize(
    "cells",
    [
        "delegated=0 delegation_reason=not-attempted:done | delegation=na:by-hand",
        "delegated=2 | runs=r1,r2 | delegation=na:by-hand",
        "delegated=0 delegation_reason=not-attempted:done | delegation=na",
    ],
)
def test_na_is_refused_beside_any_count_on_a_code_lane(seam: _Seam, cells: str) -> None:
    _refused(seam, _row(f"pr=repo#12 | {cells}"))


def test_row_verb_door_refuses_na_beside_a_zero_count() -> None:
    argv = ["row", "TERMINAL", "--actor", "claude:sonnet", "--kv", "pr=repo#12"]
    argv += ["--kv", "delegation=na:by-hand"]
    argv += ["--kv", "delegated=0 delegation_reason=not-attempted:done"]

    assert "OMN-28857" in terminal_refusals(argv, None)[0]


def test_append_door_leaves_a_row_with_no_delegation_cell_to_the_grammar(
    seam: _Seam,
) -> None:
    receipt = seam.send(_row("pr=repo#12 | outcome=handed-off"))

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED


@pytest.mark.parametrize("identity", ["actor=script:runner", "model=none"])
def test_machine_identities_stay_exempt(seam: _Seam, identity: str) -> None:
    _accepted(seam, _row("pr=repo#12 | delegation=na:machine", identity))
