# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the delegation projection once, per backend: runs, accepted, rejected, median latency and tokens per second (OMN-27910).

The projection is read in one read only transaction on the remote database command the settings name, over ssh. The
database does the grouping, so no prompt, no answer text and no single run leaves it: one row per backend id. A read that
fails is a result with ``ok`` false and the reason, never an empty table, so a silent backend is told from a broken read.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable, Mapping, Sequence

from pydantic import ValidationError

from omnimarket.nodes.node_delegation_backend_results_effect.models import (
    ModelBackendResultRow,
    ModelBackendResultsRequest,
    ModelBackendResultsResult,
    ModelBackendResultsSettings,
)

CommandRunner = Callable[[Sequence[str], int], tuple[int, str, str]]

# The first line of a complete answer, so an empty window is told from an answer that never came.
READ_MARKER = "backend-results-read"
NOT_ROUTED_PREFIX = "not routed"
UNANSWERED_NAME = "none"


def results_sql(request: ModelBackendResultsRequest) -> str:
    """The one read only transaction: a marker line, then one ``R <json>`` line per backend id."""
    sources = ", ".join(f"'{name}'" for name in request.data_sources)
    return "\n".join(
        [
            "BEGIN READ ONLY;",
            f"SELECT '{READ_MARKER}';",
            "WITH runs AS ("
            "SELECT coalesce(nullif(btrim(backend_id), ''), '(none)') AS backend_id, "
            "coalesce(model_name, '') AS model_name, "
            "(coalesce(quality_gate_passed, false) AND terminal_ok IS NOT FALSE) AS accepted, "
            f"(coalesce(model_name, '') LIKE '{NOT_ROUTED_PREFIX}%' OR coalesce(model_name, '') = '{UNANSWERED_NAME}' "
            f"OR btrim(coalesce(backend_id, '')) = '{NOT_ROUTED_PREFIX}') AS not_routed, "
            'latency_ms, tokens_output, "timestamp" AS seen_at '
            "FROM delegation_events "
            f"WHERE data_source IN ({sources}) "
            f"AND \"timestamp\" >= now() - interval '{request.window_hours} hours') "
            "SELECT 'R ' || row_to_json(t)::text FROM ("
            "SELECT backend_id, "
            f"coalesce(max(model_name) FILTER (WHERE NOT not_routed AND model_name <> ''), '') AS model_name, "
            "count(*)::int AS runs, "
            "(count(*) FILTER (WHERE accepted))::int AS accepted, "
            "(count(*) FILTER (WHERE NOT accepted))::int AS rejected, "
            "(count(*) FILTER (WHERE not_routed))::int AS not_routed, "
            "(percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) "
            "FILTER (WHERE NOT not_routed AND latency_ms > 0))::float8 AS median_latency_ms, "
            "(sum(tokens_output) FILTER (WHERE NOT not_routed AND latency_ms > 0 AND tokens_output > 0) "
            "/ nullif(sum(latency_ms) FILTER (WHERE NOT not_routed AND latency_ms > 0 AND tokens_output > 0) / 1000.0, 0))"
            "::float8 AS tokens_per_second, "
            "to_char(max(seen_at) AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') AS last_seen "
            "FROM runs GROUP BY backend_id ORDER BY count(*) DESC, backend_id) t;",
            "COMMIT;",
        ]
    )


def remote_script(settings: ModelBackendResultsSettings, sql: str) -> str:
    """The remote shell text: the database command reading the SQL from a quoted here document."""
    return f"{shlex.join(settings.remote_command)} <<'SQL'\n{sql}\nSQL"


def ssh_argv(
    settings: ModelBackendResultsSettings, target: str, script: str
) -> list[str]:
    return [
        *settings.remote_shell,
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={settings.ssh_connect_timeout_seconds}",
        "--",
        target,
        script,
    ]


def parse_rows(stdout: str) -> tuple[ModelBackendResultRow, ...] | str:
    """The rows of a complete answer, or the reason it was not usable."""
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if READ_MARKER not in (ln.strip() for ln in lines):
        return "unparsable: the answer does not carry the read marker"
    rows: list[ModelBackendResultRow] = []
    for line in lines:
        kind, _, body = line.partition(" ")
        if kind != "R":
            continue
        try:
            rows.append(ModelBackendResultRow.model_validate(json.loads(body)))
        except (ValueError, ValidationError) as exc:
            return f"unparsable row {line.strip()[:80]!r}: {str(exc)[:100]}"
    return tuple(rows)


def _cell(value: float | None, digits: int) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def render_table(rows: Sequence[ModelBackendResultRow], window_hours: int) -> str:
    """One line per backend, fixed columns, the window named on the first line."""
    header = (
        "backend_id",
        "model",
        "runs",
        "accepted",
        "rejected",
        "not_routed",
        "median_ms",
        "tok_per_s",
        "last_seen",
    )
    body = [
        (
            r.backend_id,
            r.model_name or "-",
            str(r.runs),
            str(r.accepted),
            str(r.rejected),
            str(r.not_routed),
            _cell(r.median_latency_ms, 0),
            _cell(r.tokens_per_second, 1),
            r.last_seen or "-",
        )
        for r in rows
    ]
    widths = (
        [max(len(h), *(len(line[i]) for line in body)) for i, h in enumerate(header)]
        if body
        else [len(h) for h in header]
    )
    lines = [f"delegation results by backend, last {window_hours} hours"]
    for line in (header, *body):
        lines.append(
            "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(line)).rstrip()
        )
    if not body:
        lines.append("(no run in the window)")
    return "\n".join(lines)


class DelegationBackendResultsReader:
    """``read(request) -> result``; the settings, the command runner and the environment are given, never built here."""

    def __init__(
        self,
        settings: ModelBackendResultsSettings,
        runner: CommandRunner,
        environ: Mapping[str, str],
    ) -> None:
        self._settings = settings
        self._runner = runner
        self._environ = environ

    def handle(self, request: ModelBackendResultsRequest) -> ModelBackendResultsResult:
        """The dispatch entrypoint: the same read as ``read``."""
        return self.read(request)

    def read(self, request: ModelBackendResultsRequest) -> ModelBackendResultsResult:
        target = self._environ.get(self._settings.ssh_host_env, "").strip()
        if not target:
            return ModelBackendResultsResult(
                ok=False,
                window_hours=request.window_hours,
                reason=f"remote target variable {self._settings.ssh_host_env} is unset",
            )
        script = remote_script(self._settings, results_sql(request))
        code, out, err = self._runner(
            ssh_argv(self._settings, target, script),
            self._settings.read_timeout_seconds,
        )
        if code != 0:
            tail = (err or out).strip().splitlines()[-1:] or ["no answer"]
            return ModelBackendResultsResult(
                ok=False,
                window_hours=request.window_hours,
                reason=f"exit {code}: {tail[0][:200]}",
            )
        parsed = parse_rows(out)
        if isinstance(parsed, str):
            return ModelBackendResultsResult(
                ok=False, window_hours=request.window_hours, reason=parsed
            )
        return ModelBackendResultsResult(
            ok=True,
            window_hours=request.window_hours,
            rows=parsed,
            table=render_table(parsed, request.window_hours),
        )


__all__: list[str] = [
    "NOT_ROUTED_PREFIX",
    "READ_MARKER",
    "UNANSWERED_NAME",
    "CommandRunner",
    "DelegationBackendResultsReader",
    "parse_rows",
    "remote_script",
    "render_table",
    "results_sql",
    "ssh_argv",
]
