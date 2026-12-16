# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Parsers and the file writer of the queue-status readings.

Pure functions over recorded-shape text: the liveness receipt, the ledger TERMINAL rows (the delegation accounting logic,
ported in so no module is loaded by file path) and the reader node's --out answer.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_queue_status_readings_effect.models import (
    ModelDelegationShareReading,
    ModelDrainMapReading,
    ModelLivenessReading,
)

_ROW_RE = re.compile(
    r"^\s*(?:-\s*)?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|\+00:00))"
    r"\s*\|\s*([^|]+?)\s*\|"
)
_WORD_RE = re.compile(r"([a-z_][a-z0-9_]*)=(\S*)")
_PAREN_REASON_RE = re.compile(r"\(([^)]*)\)")
_ACCOUNTING_KEYS = frozenset(
    {"delegated", "runs", "delegation_reason", "codex", "jev", "lab_agent"}
)
_EMPTY_CITATIONS = frozenset({"", "none"})
_READER_FIELD_RE = {
    key: re.compile(rf"\b{key}=(\S+)")
    for key in ("status", "source", "reason", "matched", "elapsed_s")
}


def _utc_stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _liveness_payload(envelope: Any) -> dict[str, Any] | None:
    """The projection payload: result.terminal_payload, or result itself when it carries the payload."""
    result = envelope.get("result") if isinstance(envelope, dict) else None
    if not isinstance(result, dict):
        return None
    nested = result.get("terminal_payload")
    if isinstance(nested, dict) and "ok" in nested:
        return nested
    return result if "ok" in result else None


def parse_liveness_receipt(stdout: str) -> ModelLivenessReading:
    """Read the node_projection_read_effect receipt; an empty or refused projection is UNKNOWN, never healthy."""
    for line in reversed(stdout.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            payload = _liveness_payload(json.loads(line))
        except ValueError:
            continue
        if payload is None:
            continue
        if not payload["ok"]:
            reason = str(payload.get("error") or "refused")
            detail = " ".join(str(payload.get("detail") or "").split())[:240]
            return ModelLivenessReading(
                status="UNKNOWN", reason=f"{reason}: {detail}" if detail else reason
            )
        rows = [row for row in payload.get("rows") or [] if isinstance(row, dict)]
        if not rows:
            return ModelLivenessReading(
                status="UNKNOWN",
                reason="the projection returned no rows: no process is declared, which is not a healthy zero",
            )
        counts: dict[str, int] = {}
        for row in rows:
            verdict = str(row.get("verdict") or "unreported")
            counts[verdict] = counts.get(verdict, 0) + 1
        partial = payload.get("truncated") or payload.get("next_cursor")
        return ModelLivenessReading(
            status="OK",
            reason=f"partial: first {len(rows)} rows of more" if partial else "",
            process_count=len(rows),
            verdict_counts=counts,
        )
    tail = " ".join(stdout.split())[-200:]
    return ModelLivenessReading(
        status="UNKNOWN", reason=f"onex node exited 0 without a result: {tail}"
    )


def _accounting_tokens(cell: str) -> dict[str, str]:
    """Accounting key=value words from the start of one cell; reading stops at the first bare word."""
    found: dict[str, str] = {}
    for word in cell.split():
        match = _WORD_RE.fullmatch(word)
        if match is None:
            break
        if match.group(1) in _ACCOUNTING_KEYS:
            found[match.group(1)] = match.group(2)
    return found


def _terminal_fields(line: str, end: int) -> tuple[str, dict[str, str]]:
    lane = ""
    fields: dict[str, str] = {}
    for raw in line[end:].split("|"):
        cell = raw.strip()
        if cell.startswith("lane=") and not lane:
            lane = cell.split("=", 1)[1].split()[0] if cell[5:].strip() else ""
        tokens = _accounting_tokens(cell)
        for key, value in tokens.items():
            fields.setdefault(key, value)
        if "delegated" in tokens and "delegation_reason" not in fields:
            reason = _PAREN_REASON_RE.search(cell)
            if reason is not None and reason.group(1).strip():
                fields["delegation_reason"] = reason.group(1).strip()
    return lane, fields


def _citations(value: str) -> int:
    return len(
        [part for part in value.split(",") if part.strip() not in _EMPTY_CITATIONS]
    )


def compute_delegation_share(
    rows_text: str, since: datetime
) -> ModelDelegationShareReading:
    """Per-lane share over the TERMINAL rows at or after ``since``: delegating, zero with a reason, silent."""
    delegating: set[str] = set()
    zero_with_reason: set[str] = set()
    lanes: set[str] = set()
    runs_cited = codex = jev = 0
    for line in rows_text.splitlines():
        match = _ROW_RE.match(line)
        if match is None or match.group(2).strip() != "TERMINAL":
            continue
        try:
            stamp = datetime.fromisoformat(match.group(1).replace("Z", "+00:00"))
        except ValueError:
            continue
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        if stamp < since:
            continue
        lane, fields = _terminal_fields(line, match.end())
        if not lane:
            continue
        lanes.add(lane)
        cited_codex = _citations(fields.get("codex", ""))
        cited_jev = _citations(fields.get("jev", ""))
        codex += cited_codex
        jev += cited_jev
        cited_runs = _citations(fields.get("runs", ""))
        try:
            delegated: int | None = int(fields["delegated"])
        except (KeyError, ValueError):
            delegated = None
        if delegated is not None and delegated > 0:
            runs_cited += cited_runs
            if cited_runs or cited_codex or cited_jev:
                delegating.add(lane)
        elif delegated is None and (cited_codex or cited_jev):
            delegating.add(lane)
        elif delegated == 0 and fields.get("delegation_reason", "").strip():
            zero_with_reason.add(lane)
    zero_only = zero_with_reason - delegating
    silent = lanes - delegating - zero_only
    return ModelDelegationShareReading(
        since=_utc_stamp(since),
        lanes=len(lanes),
        lanes_delegating=len(delegating),
        lanes_zero_with_reason=len(zero_only),
        lanes_silent=len(silent),
        runs_cited=runs_cited,
        codex_cited=codex,
        jev_cited=jev,
        nothing_delegated=tuple(sorted(lanes - delegating)),
    )


def drain_reading_from_reader(
    stdout: str, stderr: str, rows_path: Path, hours: int
) -> ModelDrainMapReading:
    """The reader's --out answer: ``rows=<n> path=<p>`` on stdout and one READER summary line on stderr."""
    fields = {
        key: (m.group(1) if (m := pattern.search(stderr)) else "")
        for key, pattern in _READER_FIELD_RE.items()
    }
    printed = re.search(r"\brows=(\d+)\b", stdout)
    if printed is None or fields["status"] not in ("ok", "stale"):
        reason = fields["reason"] or fields["status"] or "no answer"
        return ModelDrainMapReading(status="UNKNOWN", hours=hours, reason=reason)
    try:
        elapsed = float(fields["elapsed_s"] or 0)
    except ValueError:
        elapsed = 0.0
    return ModelDrainMapReading(
        status="OK",
        hours=hours,
        source=fields["source"],
        reason=fields["reason"],
        matched=int(fields["matched"] or printed.group(1)),
        elapsed_s=elapsed,
        rows_path=str(rows_path),
        rows_bytes=rows_path.stat().st_size if rows_path.is_file() else 0,
    )


def write_reading(
    directory: Path, name: str, payload: dict[str, Any], produced_at: datetime
) -> Path:
    """Write ``<directory>/<name>.json`` atomically with the payload and produced_at."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{name}.json"
    body = {**payload, "produced_at": _utc_stamp(produced_at)}
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(body, handle, sort_keys=True)
            handle.write("\n")
        Path(tmp).replace(target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target


__all__: list[str] = [
    "compute_delegation_share",
    "drain_reading_from_reader",
    "parse_liveness_receipt",
    "write_reading",
]
