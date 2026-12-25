# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ProtocolLedgerRowsReader that answers from rows the test hands it and opens no file (OMN-20547)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from omnimarket.handlers.rules_ledger_claims import claim_lane
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError


def quiet_heartbeat_row() -> str:
    """One quiet lane's STATUS row stamped now: a live ledger always has a row in its last hour, and it opens no claim."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{stamp} | STATUS | lane=ledger-heartbeat | principal=p | alive"


def render_open_claims(lines: Sequence[str]) -> tuple[str, ...]:
    """What the work-ledger ``open-claims`` point query answers for a recorded window: its heading and one ``OPEN-CLAIM`` line per
    CLAIM that no later TERMINAL or RELEASE of its lane closed, with the stamp of the lane's newest row and the opening CLAIM's
    ``cause``, ``fix`` and ``adopted`` cells at the tail (OMN-26387)."""
    rows = sorted(
        (
            [cell.strip() for cell in line.split(" | ")]
            for line in lines
            if " | " in line
        ),
        key=lambda cells: cells[0],
    )
    open_by_lane: dict[str, list[list[str]]] = {}
    newest: dict[str, str] = {}
    for cells in rows:
        lane = claim_lane(" | ".join(cells))
        if lane is None:
            continue
        newest[lane] = cells[0]
        if cells[1] == "CLAIM":
            open_by_lane.setdefault(lane, []).append(cells)
        elif cells[1] in ("TERMINAL", "RELEASE"):
            open_by_lane.pop(lane, None)

    def cell(cells: list[str], key: str) -> str:
        return next((c[len(key) + 1 :] for c in cells if c.startswith(f"{key}=")), "")

    answer = ["open-claims since=beginning"]
    for lane, claims in open_by_lane.items():
        for cells in claims:
            tail = "".join(
                f" | {key}={cell(cells, key)}"
                for key in ("cause", "fix", "adopted")
                if cell(cells, key)
            )
            answer.append(
                f"OPEN-CLAIM lane={lane} claim={cells[0]} db:1 "
                f"ticket={cell(cells, 'ticket').split()[0] if cell(cells, 'ticket') else 'none'} "
                f"pr={cell(cells, 'pr').split()[0] if cell(cells, 'pr') else 'none'} plan=none "
                f"newest-row={newest[lane]} kind=STATUS age=0m rows=1 host=none run=none leases=none liveness=unknown{tail}"
            )
    return tuple(answer)


class FakeLedgerRows:
    """Rows by type; every call is kept so a test asserts which reader named which window."""

    def __init__(self, lines: Sequence[str] = (), error: str = "") -> None:
        self.lines = list(lines)
        self.error = error
        self.calls: list[tuple[str, int, tuple[str, ...]]] = []
        #: The lanes each call named, parallel to ``calls`` (empty tuple: every lane).
        self.lanes_asked: list[tuple[str, ...]] = []
        #: The open-claims point reads, as (reader, window_hours).
        self.point_calls: list[tuple[str, int]] = []

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        """The open-claims point query over the same recorded window; every call is kept in ``calls`` and ``point_calls``."""
        self.point_calls.append((reader, window_hours))
        if self.error:
            raise LedgerReadError(self.error)
        return render_open_claims(self.lines)

    def rows(
        self,
        *,
        reader: str,
        window_hours: int,
        kinds: Sequence[str] = (),
        lanes: Sequence[str] = (),
    ) -> tuple[str, ...]:
        self.calls.append((reader, window_hours, tuple(kinds)))
        self.lanes_asked.append(tuple(lanes))
        if self.error:
            raise LedgerReadError(self.error)
        # A line with no " | " cell is a continuation of a multi-line row: the reader passes it through.
        return tuple(
            line
            for line in self.lines
            if (not kinds or " | " not in line or line.split(" | ")[1] in kinds)
            and (not lanes or " | " not in line or claim_lane(line) in lanes)
        )
