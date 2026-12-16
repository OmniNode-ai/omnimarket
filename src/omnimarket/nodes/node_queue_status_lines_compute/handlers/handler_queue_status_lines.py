# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Turn the three reading files into the three queue-status lines; a missing, old or unreadable file is a typed UNKNOWN."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from omnimarket.nodes.node_queue_status_lines_compute.models import (
    ModelQueueStatusLinesRequest,
    ModelQueueStatusLinesResult,
    ModelReadingLine,
)

Name = Literal["drain_map", "delegation_share", "liveness"]
Render = Callable[[dict[str, Any], int | None], ModelReadingLine]


def _load(
    text: str | None, label: str, now: datetime, max_age: int
) -> tuple[dict[str, Any] | None, int | None, str]:
    """The reading, its age in seconds and, when it is unusable, why."""
    if text is None:
        return None, None, f"missing: {label}"
    try:
        body = json.loads(text)
        if not isinstance(body, dict):
            raise ValueError("not an object")
        produced = datetime.fromisoformat(
            str(body["produced_at"]).replace("Z", "+00:00")
        )
        if produced.tzinfo is None:
            produced = produced.replace(tzinfo=UTC)
        age = int((now - produced).total_seconds())
    except (ValueError, KeyError, TypeError) as exc:
        return None, None, f"unreadable: {label}: {exc}"
    if age > max_age:
        return None, age, f"older than {max_age}s: {label}"
    return body, age, ""


def _age(age: int | None) -> str:
    return "age=n/a" if age is None else f"age={age}s"


_UNKNOWN_LINE: dict[str, str] = {
    "drain_map": "drain_map: UNKNOWN {reason} {age}",
    "delegation_share": "landing delegation-share: unavailable: {reason} {age}",
    "liveness": "liveness UNKNOWN: {reason} {age}",
}


def _unknown(name: Name, age: int | None, reason: str) -> ModelReadingLine:
    return ModelReadingLine(
        name=name,
        status="UNKNOWN",
        reason=reason,
        age_seconds=age,
        line=_UNKNOWN_LINE[name].format(reason=reason, age=_age(age)),
    )


def _drain(body: dict[str, Any], age: int | None) -> ModelReadingLine:
    if body.get("status") != "OK":
        return _unknown("drain_map", age, str(body.get("reason") or "no answer"))
    return ModelReadingLine(
        name="drain_map",
        status="OK",
        age_seconds=age,
        line=(
            f"drain_map: source={body.get('source', '')} window={body.get('hours', '')}h "
            f"rows={body.get('matched', 0)} {_age(age)}"
        ),
    )


def _share(body: dict[str, Any], age: int | None) -> ModelReadingLine:
    if body.get("status") != "OK":
        return _unknown("delegation_share", age, str(body.get("reason") or "no answer"))
    return ModelReadingLine(
        name="delegation_share",
        status="OK",
        age_seconds=age,
        line=(
            f"landing delegation-share: lanes={body.get('lanes', 0)} "
            f"delegating={body.get('lanes_delegating', 0)} "
            f"zero-with-reason={body.get('lanes_zero_with_reason', 0)} "
            f"silent={body.get('lanes_silent', 0)} runs={body.get('runs_cited', 0)} {_age(age)}"
        ),
    )


def _liveness(body: dict[str, Any], age: int | None) -> ModelReadingLine:
    if body.get("status") != "OK":
        return _unknown("liveness", age, str(body.get("reason") or "no answer"))
    counts = body.get("verdict_counts") or {}
    verdicts = ",".join(f"{key}={counts[key]}" for key in sorted(counts))
    return ModelReadingLine(
        name="liveness",
        status="OK",
        reason=str(body.get("reason") or ""),
        age_seconds=age,
        line=f"liveness OK: processes={body.get('process_count', 0)} {verdicts} {_age(age)}",
    )


class HandlerQueueStatusLines:
    """Pure over the file texts it is given: never raises, every failure is a typed UNKNOWN line."""

    def handle(
        self, request: ModelQueueStatusLinesRequest
    ) -> ModelQueueStatusLinesResult:
        now = request.now if request.now.tzinfo else request.now.replace(tzinfo=UTC)
        plan: tuple[tuple[Name, str, str | None, Render], ...] = (
            ("drain_map", "drain-map", request.drain_map, _drain),
            ("delegation_share", "delegation-share", request.delegation_share, _share),
            ("liveness", "liveness", request.liveness, _liveness),
        )
        readings: list[ModelReadingLine] = []
        for name, label, text, render in plan:
            body, age, reason = _load(text, label, now, request.max_age_seconds)
            readings.append(
                _unknown(name, age, reason) if body is None else render(body, age)
            )
        return ModelQueueStatusLinesResult(
            lines=tuple(r.line for r in readings), readings=tuple(readings)
        )


__all__: list[str] = ["HandlerQueueStatusLines"]
