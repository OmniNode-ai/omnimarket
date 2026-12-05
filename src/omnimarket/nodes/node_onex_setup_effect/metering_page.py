# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read an ``onex metering --json`` answer for the Dashboard's Usage panel
(OMN-26620 AC48)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

_LOG_NAME = "omnimarket.nodes.node_onex_setup_effect.metering_page"


def _log() -> Any:
    import logging

    return logging.getLogger(_LOG_NAME)


def _g(key: str) -> str:
    """One of the page's words from tui_design.yaml (AC8: none is written here)."""
    return str(getattr(tui_design().metering_page, key))


def _coerce(payload: Any) -> Mapping[str, Any] | None:
    if isinstance(payload, Mapping):
        return payload
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
            if isinstance(value, Mapping):
                return value
        except (ValueError, TypeError):
            # Non-JSON text falls through to the line-by-line loop below.
            pass
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    value = json.loads(line)
                    if isinstance(value, Mapping):
                        return value
                except (ValueError, TypeError):
                    continue
        return None
    return None


def _compact_tokens(value: Any) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _money(value: Any, unmeasured: str) -> str:
    if value is None:
        return unmeasured
    if isinstance(value, str) and value.strip().lower() in (
        "",
        "null",
        "none",
        "unknown",
    ):
        return unmeasured
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return unmeasured
    # A true zero that was measured stays a number; null/unmeasured handled above.
    return f"${dec.quantize(Decimal('0.01')):,}"


def _task_count(payload: Mapping[str, Any], summary: Mapping[str, Any]) -> int:
    for key in ("runs_total", "tasks", "total_tasks", "task_count"):
        value = payload.get(key, summary.get(key))
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                pass
    return 0


def _period(payload: Mapping[str, Any], summary: Mapping[str, Any]) -> str:
    window = payload.get("window", summary.get("window"))
    if isinstance(window, Mapping):
        label = window.get("label")
        if isinstance(label, str) and label:
            return label
    for key in ("period", "window_label"):
        value = payload.get(key, summary.get(key))
        if isinstance(value, str) and value:
            return value
    return "this week"


def _summary_mapping(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    candidate = payload.get("summary_json")
    if isinstance(candidate, Mapping):
        return candidate
    candidate = payload.get("summary")
    if isinstance(candidate, Mapping):
        return candidate
    # The metering row spreads summary_json at top level.
    return payload


@dataclass(frozen=True)
class MeteringSummary:
    """What the By model panel shows: the totals as words, and one row per model:
    name, tasks, tokens, cost and savings."""

    period: str
    tasks: int
    tokens: str
    cost: str
    saved: str
    models: tuple[tuple[str, int, str, str, str], ...]


def parse_metering(payload: Any) -> MeteringSummary | None:
    """The totals and per-model rows of an ``onex metering`` answer, or None when it is not one.

    A figure that was not measured reads "Not measured", never 0."""
    report = _coerce(payload)
    if report is None:
        return None
    summary = _summary_mapping(report)
    unmeasured = _g("unmeasured")
    try:
        tokens_total = int(
            report.get("tokens_in", summary.get("tokens_in", 0)) or 0
        ) + int(report.get("tokens_out", summary.get("tokens_out", 0)) or 0)
    except (TypeError, ValueError):
        tokens_total = 0
    rows: list[tuple[str, int, str, str, str]] = []
    for row in report.get("by_model", summary.get("by_model", [])) or []:
        if not isinstance(row, Mapping):
            continue
        try:
            runs = int(row.get("runs", row.get("tasks", 0)))
        except (TypeError, ValueError):
            runs = 0
        try:
            tokens = int(row.get("tokens_in", 0) or 0) + int(
                row.get("tokens_out", 0) or 0
            )
        except (TypeError, ValueError):
            tokens = 0
        measured = row.get("runs_measured")
        # A money figure that covers only some of the model's runs is marked.
        mark = "*" if isinstance(measured, int) and 0 < measured < runs else ""
        spent = _money(row.get("spend_usd", row.get("cost")), unmeasured)
        saved = _money(row.get("savings_usd"), unmeasured)
        rows.append(
            (
                str(row.get("model", "")).strip(),
                runs,
                _compact_tokens(tokens),
                spent + mark if spent != unmeasured else spent,
                saved + mark if saved != unmeasured else saved,
            )
        )
    return MeteringSummary(
        period=_period(report, summary),
        tasks=_task_count(report, summary),
        tokens=_compact_tokens(tokens_total),
        cost=_money(report.get("spend_usd", summary.get("spend_usd")), unmeasured),
        saved=_money(report.get("savings_usd", summary.get("savings_usd")), unmeasured),
        models=tuple(rows),
    )
