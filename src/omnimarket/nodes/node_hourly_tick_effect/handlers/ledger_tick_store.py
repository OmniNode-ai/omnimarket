# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly tick's checkpoint state as ledger rows, never a file that lives on one host.

The tick kept two files under the registry root: an append-only checkpoint markdown (one
``60m checkpoint:`` line per hour, a completion line per fire and the orchestrator's own dated
lines, about 6 MB by 2026-12) and ``linear-sweep-last.txt``, the pointer to the last hour the
Linear sweep read. A lab host that fires the tick never had them, so prepare ended in
``FileNotFoundError`` (measured 2026-12-14).

What the tick needs is small: when the last checkpoint was, when the sweep last read and the
recent facts. All of it is in the work ledger, which every host writes through the bus. A
checkpoint is a STATUS row of ``lane=hourly-tick`` with ``state=hourly-checkpoint``, the sweep
pointer a STATUS row with ``state=hourly-sweep-pointer`` whose ``sweep_since=`` cell is the pointer,
and the completion a STATUS row with ``state=hourly-completion``. Reading takes the newest row, so a
ledger with none yet is an empty store (the first tick on a host reads one hour back), not an error.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Sequence

from omnimarket.handlers.ledger_append_via_node import (
    append_row_via_bus,
    request_id_for,
)

LANE = "hourly-tick"
LANE_CELL = f"lane={LANE}"
CHECKPOINT_STATE = "state=hourly-checkpoint"
POINTER_STATE = "state=hourly-sweep-pointer"
COMPLETION_STATE = "state=hourly-completion"
APPEND_COMMAND_ENV = "ONEX_WORK_LEDGER_COMMAND"
#: How far back a read looks for the tick's own rows. A 72 hour read timed out (2026-12-14), so the
#: window is a few ticks: an older checkpoint reads as none and the tick reads one hour back.
STORE_LOOKBACK_HOURS = 6
_NAMESPACE = uuid.UUID("5b1c8e3a-6d2f-4a97-9c41-0e8f7a2d6b15")
TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

Append = Callable[[str], str]


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.split("|")]


def is_tick_row(line: str) -> bool:
    return LANE_CELL in _cells(line)


def _is_state_row(line: str, state: str) -> bool:
    cells = _cells(line)
    return (
        len(cells) >= 4
        and TS.fullmatch(cells[0]) is not None
        and cells[1] == "STATUS"
        and LANE_CELL in cells
        and state in cells
    )


def _cell_value(line: str, key: str) -> str | None:
    for cell in _cells(line):
        if cell.startswith(f"{key}="):
            return cell[len(key) + 1 :]
    return None


def bus_append(row: str) -> str:
    """Send one row over the ledger bus append path; a refusal fails the tick, loudly."""
    ok, detail = append_row_via_bus(
        row,
        lane=LANE,
        request_id=request_id_for(_NAMESPACE, row),
        command_env=APPEND_COMMAND_ENV,
    )
    if not ok:
        raise OSError(f"hourly-tick: ledger append refused: {detail}")
    return detail


class LedgerTickStore:
    """The tick's state, read from a window of ledger rows and written as new rows."""

    def __init__(self, rows: Sequence[str], append: Append = bus_append) -> None:
        self.rows = list(rows)
        self._append = append

    def last_checkpoint(self) -> str | None:
        found = [_cells(x)[0] for x in self.rows if _is_state_row(x, CHECKPOINT_STATE)]
        return max(found) if found else None

    def sweep_pointer(self) -> str | None:
        found = [
            (_cells(x)[0], value)
            for x in self.rows
            if _is_state_row(x, POINTER_STATE)
            and (value := _cell_value(x, "sweep_since")) is not None
            and TS.fullmatch(value)
        ]
        return max(found)[1] if found else None

    def unreadable_pointer(self) -> str | None:
        """Why the newest sweep pointer row holds no time; None when it does or no row is there."""
        found = [
            (_cells(x)[0], _cell_value(x, "sweep_since") or "")
            for x in self.rows
            if _is_state_row(x, POINTER_STATE)
        ]
        if not found:
            return None
        at, value = max(found, key=lambda row: row[0])
        if TS.fullmatch(value):
            return None
        return f"hourly-tick: the sweep pointer row of {at} has no ISO-Z sweep_since: {value!r}"

    def record_checkpoint(self, now: str, text: str, sweep_since: str) -> str:
        return self._append(
            f"{now} | STATUS | {LANE_CELL} | {CHECKPOINT_STATE} | "
            f"sweep_since={sweep_since} | {' '.join(text.split())}"
        )

    def record_completion(self, now: str, text: str) -> str:
        return self._append(
            f"{now} | STATUS | {LANE_CELL} | {COMPLETION_STATE} | {' '.join(text.split())}"
        )

    def record_pointer(self, now: str) -> str:
        return self._append(
            f"{now} | STATUS | {LANE_CELL} | {POINTER_STATE} | sweep_since={now} | pointer"
        )
