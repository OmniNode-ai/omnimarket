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
from typing import Any

from omnimarket.nodes.node_projection_work_ledger.handlers.handler_work_ledger_write_guard import (
    HandlerWorkLedgerWriteGuard,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_files import (
    read_ledger_history,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
    chunk_plan,
    file_parity_digest,
    plan_history_import,
    slice_plan,
)
from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_history import (
    ModelHistoryImportPlan,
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
    file_sha256: str = "",
    database_rows: int | None = None,
    database_sha256: str = "",
    requests_written: int = 0,
) -> ModelHistoryImportResult:
    ok = state in ("PLANNED", "SPLIT", "APPLIED")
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
            "file_sha256": file_sha256,
            "database_rows": database_rows,
            "database_sha256": database_sha256,
            "requests_written": requests_written,
            "log_line": line,
            "error_message": error,
        }
    )


def _split(
    plan: ModelHistoryImportPlan, request: ModelHistoryImportRequest, into: Path
) -> int:
    """One request file per window of the plan, to be sent on the command topic by the
    host that holds the files; the runtime that reads one needs no file of its own."""
    into.mkdir(parents=True, exist_ok=True)
    parts = chunk_plan(plan, request.rows_per_request) if plan.rows else ()
    for number, part in enumerate(parts, start=1):
        carried = ModelHistoryImportRequest(
            plan=part,
            ledger_id=request.ledger_id,
            commit_every=request.commit_every,
            apply=request.apply,
            dsn_env=request.dsn_env,
            target_host=request.target_host,
        )
        (into / f"request-{number:04d}.json").write_text(
            carried.model_dump_json(), encoding="utf-8"
        )
    return len(parts)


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

    def plan(self, request: ModelHistoryImportRequest) -> ModelHistoryImportPlan:
        """The plan the request carries, else the one planned from the files it names."""
        if request.plan is not None:
            return request.plan
        ledger = Path(request.ledger_path)
        archive = (
            Path(request.archive_dir)
            if request.archive_dir
            else ledger.parent / "archive"
        )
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
        return plan

    def handle(self, request: ModelHistoryImportRequest) -> ModelHistoryImportResult:
        try:
            plan = self.plan(request)
        except (OSError, ValueError, KeyError) as exc:
            return _result("FAILED", error=f"cannot plan the import: {exc!r}")
        planned = len(plan.rows)
        file_sha = file_parity_digest(plan).sha256
        if request.split_into:
            try:
                written = _split(plan, request, Path(request.split_into))
            except OSError as exc:
                return _result("FAILED", error=f"cannot write the requests: {exc!r}")
            return _result(
                "SPLIT",
                planned=planned,
                file_sha256=file_sha,
                requests_written=written,
            )
        if not request.apply:
            return _result("PLANNED", planned=planned, file_sha256=file_sha)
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
        digests: dict[str, Any] = {
            "file_sha256": file_sha,
            "database_rows": answer.get("database_rows"),
            "database_sha256": str(answer.get("database_sha256", "")),
        }
        if not exact:
            return _result(
                "FAILED",
                planned=planned,
                inserted=inserted,
                exact=False,
                error="the database does not match the file after the import",
                **digests,
            )
        return _result(
            "APPLIED", planned=planned, inserted=inserted, exact=True, **digests
        )
