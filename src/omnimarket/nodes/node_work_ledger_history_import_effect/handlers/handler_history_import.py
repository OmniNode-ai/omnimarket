# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the work-ledger history import from a bus command (OMN-19609, plan task L3).

The planner and the writer are the ones of node_projection_work_ledger; this handler only decides whether a run may write:
no database is touched without apply, a named DSN variable, and (for a shared database) its exact host.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from omnimarket.nodes.node_projection_work_ledger.handlers.handler_work_ledger_write_guard import (
    HandlerWorkLedgerWriteGuard,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_files import (
    read_ledger_history,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
    plan_history_import,
    slice_plan,
)
from omnimarket.nodes.node_work_ledger_history_import_effect.models.model_history_import import (
    ModelHistoryImportRequest,
    ModelHistoryImportResult,
)
from omnimarket.nodes.node_work_ledger_history_import_effect.protocols.protocol_history_importer import (
    AsyncpgHistoryImporter,
    ProtocolHistoryImporter,
)


def _result(
    state: str,
    *,
    planned: int = 0,
    inserted: int = 0,
    exact: bool | None = None,
    error: str = "",
) -> ModelHistoryImportResult:
    ok = state in ("PLANNED", "APPLIED")
    line = f"history import: {state} planned_rows={planned}"
    if state == "APPLIED":
        line += f" inserted_rows={inserted} parity_exact={exact}"
    if error:
        line += f": {error}"
    return ModelHistoryImportResult.model_validate(
        {
            "status": "success" if ok else "failure",
            "exit_code": 0 if ok else 2,
            "state": state,
            "planned_rows": planned,
            "inserted_rows": inserted,
            "parity_exact": exact,
            "log_line": line,
            "error_message": error,
        }
    )


class HandlerHistoryImport:
    """Plan the import from the files; with apply, write it where the guard allows."""

    def __init__(
        self,
        importer: ProtocolHistoryImporter | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._importer: ProtocolHistoryImporter = (
            importer if importer is not None else AsyncpgHistoryImporter()
        )
        self._environ: Mapping[str, str] = (
            environ if environ is not None else os.environ
        )

    def handle(self, request: ModelHistoryImportRequest) -> ModelHistoryImportResult:
        ledger = Path(request.ledger_path)
        archive = (
            Path(request.archive_dir)
            if request.archive_dir
            else ledger.parent / "archive"
        )
        try:
            plan = plan_history_import(
                read_ledger_history(ledger, archive),
                request.ledger_id,
                infer_shifts=True,
            )
            if request.since:
                first = date.fromisoformat(request.since)
                start = datetime(first.year, first.month, first.day, tzinfo=UTC)
                stop = (
                    start + timedelta(days=request.days)
                    if request.days
                    else datetime(9999, 12, 31, tzinfo=UTC)
                )
                plan = slice_plan(plan, start, stop)
        except (OSError, ValueError, KeyError) as exc:
            return _result("FAILED", error=f"cannot plan the import: {exc!r}")
        planned = len(plan.rows)
        if not request.apply:
            return _result("PLANNED", planned=planned)
        dsn = self._environ.get(request.dsn_env, "") if request.dsn_env else ""
        if not dsn:
            return _result(
                "REFUSED",
                planned=planned,
                error="apply needs dsn_env naming a set variable",
            )
        if HandlerWorkLedgerWriteGuard.dsn_is_real(dsn) and (
            not request.target_host
            or HandlerWorkLedgerWriteGuard.dsn_host(dsn).lower()
            != request.target_host.lower()
        ):
            return _result(
                "REFUSED",
                planned=planned,
                error="a shared database is written only when target_host names its host exactly (a dev or stability lane, never production)",
            )
        try:
            answer = asyncio.run(self._importer.apply(dsn, plan, request.commit_every))
        except Exception as exc:
            return _result("FAILED", planned=planned, error=f"database write: {exc!r}")
        inserted = int(answer["inserted_rows"])
        exact = bool(answer["parity_exact"])
        if not exact:
            return _result(
                "FAILED",
                planned=planned,
                inserted=inserted,
                exact=False,
                error="the database does not match the file after the import",
            )
        return _result("APPLIED", planned=planned, inserted=inserted, exact=True)
