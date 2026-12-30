# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane run receipts the sweep closes finished lanes from (OMN-27494)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Protocol

from omnimarket.models.model_lane_result_sweep import ModelLaneRunReceipt


class ProtocolLaneRunReceipts(Protocol):
    """Every lane run receipt the source holds, one per lane (the newest wins)."""

    def read(self) -> tuple[ModelLaneRunReceipt, ...]: ...


class NoLaneRunReceipts:
    """A source that holds no receipts: the overlay names no receipt route, so the sweep closes no lane."""

    def read(self) -> tuple[ModelLaneRunReceipt, ...]:
        return ()


class DirectoryLaneRunReceipts:
    """Reads ``<dir>/**/*.json`` (the runner writes ``<dir>/<lane>/<run id>.json``), one receipt per file. A file that is not a receipt is skipped.

    The exit code is the receipt's ``exit_code``, else its ``engine_rc``. A receipt is the runner's
    own record, so a file with no lane or no status says nothing and is left out, never guessed.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def read(self) -> tuple[ModelLaneRunReceipt, ...]:
        found: dict[str, tuple[float, ModelLaneRunReceipt]] = {}
        for path in sorted(self._directory.rglob("*.json")):
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
                mtime = path.stat().st_mtime
            except (OSError, ValueError):
                continue
            if not isinstance(document, dict):
                continue
            lane = document.get("lane")
            status = document.get("status")
            if not isinstance(lane, str) or not lane or not isinstance(status, str):
                continue
            if document.get("final") is False:
                continue  # a failover attempt that another run is still carrying
            code = document.get("exit_code", document.get("engine_rc"))
            ticket = document.get("ticket")
            run_id = document.get("run_id")
            receipt = ModelLaneRunReceipt(
                lane=lane,
                ticket=ticket if isinstance(ticket, str) else "",
                status=status,
                exit_code=code
                if isinstance(code, int) and not isinstance(code, bool)
                else None,
                run_id=run_id if isinstance(run_id, str) else "",
            )
            if lane not in found or mtime >= found[lane][0]:
                found[lane] = (mtime, receipt)
        return tuple(receipt for _, receipt in found.values())


__all__ = [
    "DirectoryLaneRunReceipts",
    "NoLaneRunReceipts",
    "ProtocolLaneRunReceipts",
]
