# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check-change scan reads each ledger window once per ledger change, not once per check and tick (OMN-27272).

``LedgerClaimHolders.holder`` read the 48 hour CLAIM window and the 48 hour TERMINAL window for every check it was
asked about, and every scan tick read them again: on the dev lane host that is a 59k to 141k row window read per
check per tick on the one partition the query node serves. The bus row source holds a window read with the store's
watermark, asks the store for the watermark with a limit-bounded query (one row), and reads the window again only
when the watermark moved.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.change_sources import (
    LedgerMarkerChangeSource,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.claims import (
    LedgerClaimHolders,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ledger_rows import (
    BusLedgerRowSource,
    HeldLedgerReads,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    EnumChangeKind,
    ModelBusLedgerReadRoute,
    ModelChangeMarker,
)

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=UTC)
ROUTE = ModelBusLedgerReadRoute(route="bus", timeout_seconds=30, row_limit=20000)
CLAIM = "2026-12-10T20:00:00Z | CLAIM | lane=fix-lane-1 | check=C11 | ticket=OMN-27272 | text"
CHECKS = tuple(f"C{n}" for n in range(1, 7))


class _Store:
    """A ledger store behind the query node's request shape: window reads and one-row watermark reads, counted."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.window_reads = 0
        self.watermark_reads = 0

    def append(self, line: str) -> None:
        self.lines.append(line)

    def __call__(
        self, request: dict[str, object], timeout_s: float
    ) -> dict[str, object]:
        newest = max(line.split(" | ")[0] for line in self.lines)
        if "kinds" not in request:
            self.watermark_reads += 1
            assert request["limit"] == 1
            return {
                "status": "ok",
                "rows": [],
                "matched": 1,
                "freshness": {
                    "newest_row_ts": newest,
                    "newest_projected_at": newest,
                    "rows_read": 1,
                },
            }
        self.window_reads += 1
        kinds = request["kinds"]
        assert isinstance(kinds, list)
        rows = [line for line in self.lines if line.split(" | ")[1] in kinds]
        return {
            "status": "ok",
            "rows": [{"raw_row": line} for line in rows],
            "matched": len(rows),
        }


def _scan(source: BusLedgerRowSource, now: datetime) -> None:
    holders = LedgerClaimHolders(source, now)
    for check in CHECKS:
        holders.holder(check)


def test_full_window_reader_once_per_change_claim_windows_are_read_once_across_checks_and_ticks() -> (
    None
):
    store = _Store([CLAIM, "2026-12-10T20:10:00Z | MSG | lane=x | text"])
    held: HeldLedgerReads = {}
    source = BusLedgerRowSource(ROUTE, store, held)
    for tick in range(4):
        _scan(source, NOW + timedelta(seconds=300 * tick))
    # six checks over four ticks asked for twenty-four CLAIM and TERMINAL windows each; two were read
    assert store.window_reads == 2
    assert store.watermark_reads == 6 * 2 * 4


def test_full_window_reader_once_per_change_a_ledger_change_reads_the_window_again() -> (
    None
):
    store = _Store([CLAIM])
    source = BusLedgerRowSource(ROUTE, store, {})
    _scan(source, NOW)
    assert store.window_reads == 2
    store.append("2026-12-10T20:30:00Z | TERMINAL | lane=fix-lane-1 | text")
    _scan(source, NOW + timedelta(seconds=300))
    assert store.window_reads == 4
    holders = LedgerClaimHolders(source, NOW + timedelta(seconds=600))
    # the new TERMINAL closed the claim: a held read that ignored the change would still name the lane
    assert holders.holder("C11") is None


def test_full_window_reader_once_per_change_a_held_read_answers_a_sliding_window_from_its_rows() -> (
    None
):
    store = _Store([CLAIM])
    source = BusLedgerRowSource(ROUTE, store, {})
    marker = ModelChangeMarker(
        kind=EnumChangeKind.HOST_CHANGE,
        row_type="CLAIM",
        contains_all=("check=C11",),
    )
    changes = LedgerMarkerChangeSource(source, [marker])
    start = datetime(2026, 12, 10, 19, 0, tzinfo=UTC)
    first = changes.between(start, NOW)
    second = changes.between(start + timedelta(minutes=5), NOW + timedelta(minutes=5))
    assert len(first) == 1
    assert len(second) == 1
    assert store.window_reads == 1


def test_full_window_reader_once_per_change_an_unreadable_watermark_reads_the_window() -> (
    None
):
    store = _Store([CLAIM])

    def no_watermark(request: dict[str, object], timeout_s: float) -> dict[str, object]:
        if "kinds" not in request:
            raise TimeoutError("query node busy")
        return store(request, timeout_s)

    source = BusLedgerRowSource(ROUTE, no_watermark, {})
    _scan(source, NOW)
    # with no watermark nothing is held: every ask reads, the read is never skipped on a guess
    assert store.window_reads == 2 * len(CHECKS)
