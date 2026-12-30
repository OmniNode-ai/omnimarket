# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the evidence one fire's declared reader needs (OMN-20689).

The handler is pure; this adapter is the only code that touches the run log, the result
file and the tick's result JSON. A file that cannot be read is reported as such, never as
an empty pass.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from omnimarket.models.morning_tick.model_tick_verdict import (
    ModelTickEvidence,
    ModelVerdictPolicy,
    ModelVerdictReader,
)

_FAILED_HEADER = re.compile(r"^status: failed(\s|$)")


def _log_lines(run_log: Path) -> list[str]:
    try:
        return run_log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _result_file(path: Path | None) -> tuple[str, bool]:
    if path is None or not path.exists():
        return "absent", False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "unreadable", False
    if not text.strip():
        return "unreadable", False
    header = text.splitlines()[:4]
    return "read", any(_FAILED_HEADER.match(line) for line in header)


def _receipt(lines: list[str], node_name: str) -> dict[str, object] | None:
    found: dict[str, object] | None = None
    for raw in lines:
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict) and parsed.get("node_name") == node_name:
            found = parsed
    return found


def _tick_result(path: Path | None, fire_id: str) -> tuple[str, str, str]:
    if path is None or not path.exists():
        return "absent", "", ""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unreadable", "", ""
    if not isinstance(value, dict) or value.get("fire_id") != fire_id:
        return "unreadable", "", ""
    phase = value.get("phase")
    cls = value.get("class") or ""
    if not isinstance(phase, str) or not isinstance(cls, str):
        return "unreadable", "", ""
    return "read", phase, cls


def read_evidence(
    *,
    reader: ModelVerdictReader,
    policy: ModelVerdictPolicy,
    run_log: Path,
    run_date: str,
    fire_id: str,
    result_file: Path | None,
    tick_result_file: Path | None,
) -> ModelTickEvidence:
    """Collect what ``reader`` needs; every other field keeps its absent default."""
    lines = _log_lines(run_log)
    marker = policy.truncated_marker
    file_state, failed_header = _result_file(result_file)
    tick_state, tick_phase, tick_class = _tick_result(tick_result_file, fire_id)
    prefix = f"{reader.line_prefix} | "
    status_lines = [x for x in lines if reader.line_prefix and x.startswith(prefix)]
    failure = next(
        (
            x.replace("\r", "")[:200]
            for x in lines
            if any(x.startswith(p) for p in policy.log_failure_prefixes)
        ),
        "",
    )
    return ModelTickEvidence(
        result_file_state=file_state,
        result_file_failed_header=failed_header,
        truncated_marker_seen=any(
            x == marker or x.startswith(f"{marker} ") for x in lines
        ),
        receipt=_receipt(lines, reader.node_name) if reader.node_name else None,
        run_date=run_date,
        status_line=status_lines[-1] if status_lines else None,
        tick_result_state=tick_state,
        tick_result_phase=tick_phase,
        tick_result_class=tick_class,
        adoption_lines=tuple(x.strip() for x in lines),
        log_failure_line=failure,
    )
