# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The compared-tick ledger and the controller tick audit (OMN-23757).

The ledger holds the controller ticks the landing tick orchestrator compared, so a later pass, a
new process, compares none of them again. The audit joins the old controller's ticks.jsonl to
that ledger by tick id and names each controller tick with no compared entry. It audits from the
oldest compared tick the ledger holds: ticks before this host began comparing are outside it.
A ledger line that does not parse raises: it is never read as not compared.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.landing_controller_tick import (
    EnumControllerTickAuditVerdict,
    ModelComparedTick,
    ModelControllerTickAuditResult,
    ModelControllerTickAuditSpec,
    ModelControllerTickLedgerRequest,
    ModelControllerTickLedgerResult,
)

_TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class HandlerControllerTickLedger:
    """Records and reads compared controller ticks, and audits them against the tick log."""

    def __init__(self) -> None:
        self._memory: list[ModelComparedTick] = []

    def handle(
        self, request: ModelControllerTickLedgerRequest
    ) -> ModelControllerTickLedgerResult:
        path = self._path(request.journal_path)
        if request.record is not None:
            if path is None:
                self._memory.append(request.record)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(request.record.model_dump_json() + "\n")
        compared = tuple(self._memory) if path is None else self._read(path)
        return ModelControllerTickLedgerResult(
            compared=compared,
            audit=None
            if request.audit is None
            else self._audit(request.audit, compared),
        )

    @staticmethod
    def _path(value: str | None) -> Path | None:
        return None if value is None else Path(os.path.expandvars(value)).expanduser()

    @staticmethod
    def _read(path: Path) -> tuple[ModelComparedTick, ...]:
        if not path.exists():
            return ()
        return tuple(
            ModelComparedTick.model_validate_json(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )

    def _audit(
        self,
        spec: ModelControllerTickAuditSpec,
        compared: tuple[ModelComparedTick, ...],
    ) -> ModelControllerTickAuditResult:
        unread = EnumControllerTickAuditVerdict.UNREAD
        if not compared:
            return ModelControllerTickAuditResult(
                verdict=unread, detail="no compared controller tick yet"
            )
        path = Path(os.path.expandvars(spec.controller_ticks_path)).expanduser()
        try:
            with path.open("rb") as handle:
                size = handle.seek(0, os.SEEK_END)
                start = max(0, size - spec.tail_bytes)
                handle.seek(start)
                data = handle.read(size - start)
        except OSError as exc:
            return ModelControllerTickAuditResult(
                verdict=unread, detail=type(exc).__name__
            )
        lines = data.decode("utf-8", errors="replace").splitlines()
        since = min(t.observed_at for t in compared)
        done = {t.controller_tick for t in compared}
        newest: dict[int, datetime] = {}
        # a tail that starts inside a line drops that partial line
        for line in lines[1:] if start else lines:
            row = self._tick_row(line)
            if row is None or row[1] < since:
                continue
            newest[row[0]] = max(row[1], newest.get(row[0], row[1]))
        missing = sorted(tick for tick in newest if tick not in done)
        pending = tuple(
            tick
            for tick in missing
            if (spec.now - newest[tick]).total_seconds() < spec.grace_seconds
        )
        uncompared = tuple(tick for tick in missing if tick not in pending)
        return ModelControllerTickAuditResult(
            verdict=EnumControllerTickAuditVerdict.RED
            if uncompared
            else EnumControllerTickAuditVerdict.GREEN,
            audited=len(newest),
            uncompared=uncompared,
            pending=pending,
        )

    @staticmethod
    def _tick_row(line: str) -> tuple[int, datetime] | None:
        """A finished tick's (id, ts); a receipt with no tick (deferred, degraded) is none."""
        try:
            row: object = json.loads(line)
            if not isinstance(row, dict):
                return None
            tick: object = row.get("tick")
            if isinstance(tick, bool) or not isinstance(tick, int) or tick < 1:
                return None
            at = datetime.strptime(str(row.get("ts")), _TS_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            return None
        return tick, at


__all__: list[str] = ["HandlerControllerTickLedger"]
