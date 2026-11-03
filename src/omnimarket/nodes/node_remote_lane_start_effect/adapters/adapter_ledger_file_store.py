# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ProtocolWorkLedgerStore over the ledger file and a directory of queued rows.

A lane's queued rows are one file per run, ``<outbox_dir>/<run_id>.rows``, one ledger row per line.
"""

from __future__ import annotations

from pathlib import Path


class LedgerFileStore:
    """Implements ProtocolWorkLedgerStore from files."""

    def __init__(self, ledger_path: Path, outbox_dir: Path) -> None:
        self._ledger_path = ledger_path
        self._outbox_dir = outbox_dir

    def rows_for_lane(self, lane: str) -> tuple[str, ...]:
        if not self._ledger_path.exists():
            return ()
        return tuple(
            line
            for line in self._ledger_path.read_text(encoding="utf-8").splitlines()
            if f"lane={lane}" in (cell.strip() for cell in line.split(" | "))
        )

    def queued_rows(self, lane: str, run_id: str) -> tuple[str, ...]:
        path = self._outbox_dir / f"{run_id}.rows"
        if not path.exists():
            return ()
        return tuple(
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
