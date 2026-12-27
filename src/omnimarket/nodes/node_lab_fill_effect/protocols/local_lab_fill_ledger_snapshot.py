# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The launch step's copy of the ledger rows, taken from the bus for one pass (OMN-19998).

The claim read, the fences read and the lane runner each take a ledger path. The rows live on the bus, and a file a
host still holds stops at the day the file was last written, so every claim made since reads as absent and the fill
places a second worker on a ticket a live lane holds. One pass writes the bus rows of the selection window to a file of
its own and hands that path to all three.
"""

from __future__ import annotations

from pathlib import Path

from .protocol_lab_fill_effect import LabFillPortError
from .protocol_lab_fill_ledger_rows import ProtocolLabFillLedgerRows

SNAPSHOT_NAME = "ledger-rows-from-bus.md"


def write_ledger_snapshot(
    rows: ProtocolLabFillLedgerRows, reader: str, window_hours: int, directory: Path
) -> str:
    """The path of the written snapshot; a read that is not ok refuses, so no pass runs on a partial ledger."""
    ledger = rows.read_rows(reader, window_hours)
    if ledger.status != "ok":
        raise LabFillPortError(f"ledger rows {ledger.status}: {ledger.reason}")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / SNAPSHOT_NAME
    partial = path.with_suffix(".partial")
    partial.write_text("".join(f"{line}\n" for line in ledger.lines), encoding="utf-8")
    partial.replace(path)
    return str(path)
