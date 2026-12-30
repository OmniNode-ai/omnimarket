# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One alarm row when a Temporal worker has been unconfigured for longer than the bound, one recovery row after it.

The state directory keeps, per worker module, when it was first seen unconfigured and whether the alarm row was
appended, so a restart of the unit does not restart the clock. A row that could not be appended is tried again on the
next observation. A reading informs and refuses nothing: an append error is reported in the result, never raised.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_unconfigured_worker import (
    ModelTemporalUnconfiguredWorkerRequest,
    ModelTemporalUnconfiguredWorkerResult,
)

logger = logging.getLogger(__name__)

STATE_FILE = "unconfigured-workers.json"
ALARM = "temporal-worker-unconfigured"

# An appender takes one row and returns an error text, or "" when the row was appended.
Appender = Callable[[str], str]


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_state(state_dir: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads((state_dir / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        name: entry
        for name, entry in data.items()
        if isinstance(entry, dict) and isinstance(entry.get("since"), str)
    }


def _write_state(state_dir: Path, state: dict[str, dict[str, Any]]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f"{STATE_FILE}.tmp"
    tmp.write_text(json.dumps(state) + "\n", encoding="utf-8")
    tmp.replace(state_dir / STATE_FILE)


def _no_appender(row: str) -> str:
    return "no appender is configured for the alarm row"


class HandlerTemporalUnconfiguredWorker:
    """Turn one observation of one worker into at most one alarm or recovery row."""

    def __init__(
        self,
        *,
        alarm_after_s: float = 3600.0,
        row_lane: str = "temporal-health-alarm",
        row_actor: str = "script:temporal-health-alarm",
        row_ticket: str = "",
        owner: str = "orchestrator",
        owner_line: str = "declare the setting the worker names in its error log for this host",
        append: Appender | None = None,
    ) -> None:
        self._alarm_after_s = alarm_after_s
        self._row_lane = row_lane
        self._row_actor = row_actor
        self._row_ticket = row_ticket
        self._owner = owner
        self._owner_line = owner_line
        self._append: Appender = append or _no_appender

    def handle(
        self, request: ModelTemporalUnconfiguredWorkerRequest
    ) -> ModelTemporalUnconfiguredWorkerResult:
        state = _read_state(request.state_dir)
        entry = state.get(request.module)
        if request.serving:
            return self._served(request, state, entry)
        if entry is None:
            entry = {"since": _stamp(request.read_at), "alarmed": False}
            state[request.module] = entry
            _write_state(request.state_dir, state)
        since = str(entry["since"])
        age_s = (request.read_at - datetime.fromisoformat(since)).total_seconds()
        if entry.get("alarmed") or age_s <= self._alarm_after_s:
            return ModelTemporalUnconfiguredWorkerResult(since=since)
        row = self._row(
            request,
            "alarm",
            since,
            f"owner={self._owner}",
            f"owner_line={self._owner_line}",
            f"Temporal worker {request.module} on {request.host} has been unconfigured since {since}; its queue has no worker",
        )
        error = self._append(row)
        if not error:
            entry["alarmed"] = True
            _write_state(request.state_dir, state)
        return self._result("alarm", row, since, error)

    def _served(
        self,
        request: ModelTemporalUnconfiguredWorkerRequest,
        state: dict[str, dict[str, Any]],
        entry: dict[str, Any] | None,
    ) -> ModelTemporalUnconfiguredWorkerResult:
        if entry is None:
            return ModelTemporalUnconfiguredWorkerResult()
        since = str(entry["since"])
        row, error = "", ""
        if entry.get("alarmed"):
            row = self._row(
                request,
                "recovered",
                since,
                f"Temporal worker {request.module} on {request.host} is served again",
            )
            error = self._append(row)
        if not error:
            del state[request.module]
            _write_state(request.state_dir, state)
        if not row:
            return ModelTemporalUnconfiguredWorkerResult(since=since)
        return self._result("recovery", row, since, error)

    def _row(
        self,
        request: ModelTemporalUnconfiguredWorkerRequest,
        state: str,
        since: str,
        *tail: str,
    ) -> str:
        cells = [
            f"{_stamp(request.read_at)} | STATUS",
            f"lane={self._row_lane}",
            "src=alarm",
            f"actor={self._row_actor}",
            "model=none",
            f"alarm={ALARM}",
        ]
        if self._row_ticket:
            cells.append(f"ticket={self._row_ticket}")
        cells += [
            f"host={request.host}",
            f"state={state}",
            f"module={request.module}",
            f"since={since}",
            *tail,
        ]
        return " | ".join(cells)

    def _result(
        self, kind: str, row: str, since: str, error: str
    ) -> ModelTemporalUnconfiguredWorkerResult:
        if error:
            logger.warning("temporal unconfigured-worker row not appended: %s", error)
        return ModelTemporalUnconfiguredWorkerResult.model_validate(
            {
                "row_kind": kind,
                "row": row,
                "since": since,
                "outcome": "unappended" if error else "appended",
                "error": error,
            }
        )
