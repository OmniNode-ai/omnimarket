# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read an ``onex metering --json`` answer, and draw it as the table that /metering
prints in the onex TUI (OMN-26620 AC48, AC206)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text

from omnimarket.handlers.shown_values import shown_money
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import compact_tokens
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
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
    return compact_tokens(n)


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
    # Four places, as `onex metering` and the line under a finished task have them: a
    # small task costs less than a cent. A true zero that was measured stays a number;
    # null/unmeasured handled above.
    return shown_money(dec)


def _marked(amount: str, tasks: int, measured: Any, unmeasured: str) -> str:
    """``amount``, with a mark when it covers only some of the ``tasks``."""
    in_part = isinstance(measured, int) and 0 < measured < tasks
    return f"{amount}*" if in_part and amount != unmeasured else amount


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
    """What /metering prints: the totals, and one row per model: name, tasks,
    tokens, cost and savings."""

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
        spent = _money(row.get("spend_usd", row.get("cost")), unmeasured)
        saved = _money(row.get("savings_usd"), unmeasured)
        rows.append(
            (
                str(row.get("model", "")).strip(),
                runs,
                _compact_tokens(tokens),
                _marked(spent, runs, measured, unmeasured),
                _marked(saved, runs, measured, unmeasured),
            )
        )
    tasks = _task_count(report, summary)
    measured = report.get("runs_measured", summary.get("runs_measured"))
    spent = _money(report.get("spend_usd", summary.get("spend_usd")), unmeasured)
    saved = _money(report.get("savings_usd", summary.get("savings_usd")), unmeasured)
    return MeteringSummary(
        period=_period(report, summary),
        tasks=tasks,
        tokens=_compact_tokens(tokens_total),
        cost=_marked(spent, tasks, measured, unmeasured),
        saved=_marked(saved, tasks, measured, unmeasured),
        models=tuple(rows),
    )


class MeteringTable:
    """One row a model and one for all time, in the colours of the theme in use."""

    def __init__(self, found: MeteringSummary) -> None:
        self._rows = [
            *((name, f"{runs:,}", *rest) for name, runs, *rest in found.models),
            (
                say("usage_all_time"),
                f"{found.tasks:,}",
                found.tokens,
                found.cost,
                found.saved,
            ),
        ]
        self._note = say("metering_note")
        if any("*" in cell for row in self._rows for cell in row[3:]):
            self._note = f"{say('metering_partial')}\n{self._note}"

    @property
    def plain(self) -> str:
        """What copying gives: a line a row, the figures after two spaces."""
        return "\n".join([*("  ".join(row) for row in self._rows), self._note])

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        table = Table(
            box=None,
            pad_edge=False,
            padding=(0, 2, 0, 0),
            header_style=style("muted", "bold"),
        )
        # A long model name folds onto its own line; nothing is cut (AC79).
        table.add_column(say("metering_col_model"), overflow="fold")
        for head in ("tasks", "tokens", "cost", "saved"):
            table.add_column(say(f"metering_col_{head}"), justify="right", no_wrap=True)
        for at, (name, tasks, tokens, cost, saved) in enumerate(self._rows, 1):
            total = at == len(self._rows)
            table.add_row(
                Text(name, style("foreground", "bold")),
                Text(tasks, style("foreground", *(("bold",) if total else ()))),
                Text(tokens, style("info")),
                Text(cost, style("foreground" if cost[:1] == "$" else "muted")),
                Text(saved, style("success" if saved[:1] == "$" else "muted")),
            )
        yield table
        yield Text(self._note, style("muted"))
