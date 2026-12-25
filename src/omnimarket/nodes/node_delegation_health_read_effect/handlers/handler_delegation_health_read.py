# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read delegation_events counts with psql inside the overlay's workload (OMN-23552).

One statement in a READ ONLY transaction, in the database's own clock, printing one JSON
object. A read that fails or prints anything else becomes ``read_failure``, so the compute
answers UNREADABLE and never counts a zero.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_delegation_health_read_overlay import (
    ModelDelegationHealthReadOverlay,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    ModelBackendCount,
    ModelCauseCount,
    ModelDelegationHealthRequest,
    ModelModelCount,
    ModelOutcomeCounts,
    ModelWindowCounts,
)
from omnimarket.nodes.node_delegation_health_read_effect.models.model_delegation_health_read import (
    ModelDelegationHealthReadCommand,
    ModelDelegationHealthReadResult,
)
from omnimarket.nodes.node_delegation_health_read_effect.overlay import load_overlay

# An attempt the gate accepted; a harness attempt recorded before decisions existed carries its check verdict.
_ACCEPTED = (
    "(a->>'acceptance_decision' = 'accept' OR (a->>'acceptance_decision' IS NULL "
    "AND a->>'tier' = 'harness' AND a->>'quality_gate_passed' = 'true'))"
)


def run_process(argv: list[str], stdin: str, timeout: float) -> tuple[int, str, str]:
    done = subprocess.run(
        argv, input=stdin, capture_output=True, text=True, timeout=timeout, check=False
    )
    return done.returncode, done.stdout, done.stderr


def _windows(column: str, quiet: int) -> str:
    """The h1, window and h24 keys of one grouped row."""
    return (
        f"'h1', count(*) FILTER (WHERE {column} > now() - interval '1 hour'), "
        f"'window', count(*) FILTER (WHERE {column} > now() - interval '{quiet} minutes'), "
        f"'h24', count(*) FILTER (WHERE {column} > now() - interval '24 hours')"
    )


def _rows(select: str) -> str:
    return f"(SELECT coalesce(jsonb_agg(r.o), '[]'::jsonb) FROM ({select}) r)"


def read_sql(quiet_minutes: int) -> str:
    """The one read-only query: totals, per model, per backend and real-run outcomes."""
    quiet = int(quiet_minutes)
    day = "timestamp > now() - interval '24 hours'"
    models = (
        "SELECT jsonb_build_object("
        "'model', coalesce(nullif(model_name, ''), nullif(delegated_to, ''), '<none>'), "
        f"{_windows('timestamp', quiet)}, 'last', max(timestamp)::text) AS o "
        f"FROM delegation_events WHERE {day} "
        "GROUP BY coalesce(nullif(model_name, ''), nullif(delegated_to, ''), '<none>')"
    )
    backends = (
        "SELECT jsonb_build_object("
        "'backend_id', coalesce(nullif(a->>'backend_id', ''), '<none>'), "
        f"{_windows('e.timestamp', quiet)}, "
        f"'accepted', count(*) FILTER (WHERE {_ACCEPTED}), "
        "'last', max(e.timestamp)::text, "
        f"'last_accept', coalesce(max(e.timestamp) FILTER (WHERE {_ACCEPTED})::text, '')) AS o "
        "FROM delegation_events e, jsonb_array_elements("
        "CASE WHEN jsonb_typeof(e.attempt_history) = 'array' "
        "THEN e.attempt_history ELSE '[]'::jsonb END) a "
        f"WHERE e.{day} AND e.data_source = 'real' "
        "GROUP BY coalesce(nullif(a->>'backend_id', ''), '<none>')"
    )
    real = f"FROM delegation_events e WHERE e.{day} AND e.data_source = 'real'"
    runs = f"(SELECT jsonb_build_object({_windows('e.timestamp', quiet)}) {real})"
    # The column is read from the row as JSON, so a database without it does not fail the read.
    cause = "to_jsonb(e)->>'terminal_failure_cause'"
    causes = (
        f"SELECT jsonb_build_object('cause', {cause}, {_windows('e.timestamp', quiet)}) AS o "
        f"{real} AND nullif({cause}, '') IS NOT NULL GROUP BY {cause}"
    )
    has_cause = (
        "EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'delegation_events'::regclass "
        "AND attname = 'terminal_failure_cause' AND attnum > 0 AND NOT attisdropped)"
    )
    return (
        "BEGIN READ ONLY;\n"
        "SELECT jsonb_build_object("
        "'db_now', now()::text, "
        "'total', (SELECT count(*) FROM delegation_events), "
        "'newest', (SELECT coalesce(max(timestamp)::text, '') FROM delegation_events), "
        f"'has_cause', {has_cause}, "
        f"'models', {_rows(models)}, "
        f"'backends', {_rows(backends)}, "
        f"'runs', {runs}, "
        f"'causes', {_rows(causes)})::text;\n"
        "COMMIT;\n"
    )


def _counts(row: Mapping[str, object]) -> ModelWindowCounts:
    return ModelWindowCounts.model_validate(
        {k: row[k] for k in ("h1", "window", "h24")}
    )


class HandlerDelegationHealthRead:
    """Effect: exec psql in the overlay's workload and shape the answer for the compute."""

    def handle(
        self, request: ModelDelegationHealthReadCommand
    ) -> ModelDelegationHealthReadResult:
        overlay = load_overlay()
        argv = [
            *overlay.kubectl_command,
            "-n",
            overlay.namespace,
            "exec",
            "-i",
            overlay.workload,
            "--",
            "psql",
            "-X",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            overlay.db_user,
            "-d",
            overlay.database,
            "-tA",
        ]
        where = f"{overlay.namespace}/{overlay.workload} database {overlay.database}"
        try:
            code, out, err = run_process(
                argv, read_sql(overlay.quiet_minutes), overlay.timeout_seconds
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return self._unreadable(request, overlay, f"read of {where}: {exc}")
        if code != 0:
            return self._unreadable(
                request,
                overlay,
                f"read of {where} rc={code}: {' '.join(err.split())[-300:]}",
            )
        try:
            return self._result(request, overlay, json.loads(out.strip()))
        except (json.JSONDecodeError, KeyError, TypeError, ValidationError) as exc:
            return self._unreadable(
                request,
                overlay,
                f"read of {where} did not print the counts ({type(exc).__name__})",
            )

    @staticmethod
    def _result(
        command: ModelDelegationHealthReadCommand,
        overlay: ModelDelegationHealthReadOverlay,
        data: Mapping[str, Any],
    ) -> ModelDelegationHealthReadResult:
        models = tuple(
            ModelModelCount(model=m["model"], counts=_counts(m), last=m["last"] or "")
            for m in data["models"]
        )
        backends = tuple(
            ModelBackendCount(
                backend_id=b["backend_id"],
                counts=_counts(b),
                accepted=b["accepted"],
                last=b["last"] or "",
                last_accept=b["last_accept"],
            )
            for b in data["backends"]
        )
        outcomes = None
        if data["has_cause"]:
            outcomes = ModelOutcomeCounts(
                runs=_counts(data["runs"]),
                causes=tuple(
                    ModelCauseCount(cause=c["cause"], counts=_counts(c))
                    for c in data["causes"]
                ),
            )
        return ModelDelegationHealthReadResult(
            correlation_id=command.correlation_id,
            db_now=str(data["db_now"]),
            newest_row=str(data["newest"]),
            request=ModelDelegationHealthRequest(
                correlation_id=command.correlation_id,
                quiet_minutes=overlay.quiet_minutes,
                total_rows=data["total"],
                models=models,
                backends=backends,
                outcomes=outcomes,
                lanes_running=command.lanes_running,
            ),
        )

    @staticmethod
    def _unreadable(
        command: ModelDelegationHealthReadCommand,
        overlay: ModelDelegationHealthReadOverlay,
        why: str,
    ) -> ModelDelegationHealthReadResult:
        return ModelDelegationHealthReadResult(
            correlation_id=command.correlation_id,
            request=ModelDelegationHealthRequest(
                correlation_id=command.correlation_id,
                quiet_minutes=overlay.quiet_minutes,
                total_rows=0,
                read_failure=why,
            ),
        )
