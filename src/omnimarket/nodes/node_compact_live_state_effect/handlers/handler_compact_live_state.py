# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live state a compact session start prints, instead of a goal file days old (OMN-27699).

In this order and kept short:

1. the active-work Goal 0 block and the newest open rows of its open-items table;
2. the orchestrator lane's open inbox: MSG rows addressed to it (or ``all``) with no ACK;
3. the rulings of the window (stamp, ticket, the operator's words).

Every limit and input name comes from the node's contract. The ledger rows come from the
work-ledger reader node, under this interpreter, never from the ledger file; a reader that does
not answer is printed as unreadable and nothing is read in its place. An unset input is named on
its own line and never replaced by a guess. Read-only.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from omnimarket.nodes.node_compact_live_state_effect.models.model_compact_live_state import (
    ModelCompactLiveStateRequest,
    ModelCompactLiveStateResult,
    ModelCompactLiveStateSettings,
)

READER_MODULE = "omnimarket.nodes.node_work_ledger_reader_effect"
#: The ``status`` cells of the reader's ``READER`` line that make its exit 1 an answer.
EXIT_ONE_ANSWER_STATUSES = frozenset({"ok", "no-match"})
STDERR_TAIL_CHARS = 300
_READER_STATUS = re.compile(r"^READER reader=\S+ .*?\bstatus=(?P<status>[\w-]+)", re.M)
_SEP = " | "
_OPEN_ROW = re.compile(r"^\| [A-Z][0-9]+ ")
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

Line = tuple[bool, str]


class LedgerRowsUnavailableError(OSError):
    """The work-ledger reader node did not answer the rows read."""


def read_ledger_rows(
    reader: str, window_hours: int, kinds: Sequence[str], bound_seconds: float
) -> list[str]:
    """The rows of the window from the reader node, run once under this interpreter."""
    argv = [sys.executable, "-P", "-m", READER_MODULE, "--reader", reader]
    argv += ["--query", "rows", "--window-hours", str(window_hours)]
    for kind in kinds:
        argv += ["--kind", kind]
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=bound_seconds, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise LedgerRowsUnavailableError(
            f"the reader node timed out after its {bound_seconds:g} s bound"
        ) from exc
    except OSError as exc:
        raise LedgerRowsUnavailableError(
            f"the reader node did not start ({exc})"
        ) from exc
    answered = done.returncode == 0 or (
        done.returncode == 1
        and any(
            m["status"] in EXIT_ONE_ANSWER_STATUSES
            for m in _READER_STATUS.finditer(done.stderr)
        )
    )
    if not answered:
        tail = done.stderr.strip()[-STDERR_TAIL_CHARS:] or "stderr was empty"
        raise LedgerRowsUnavailableError(
            f"the reader node exited {done.returncode} ({tail})"
        )
    return [line for line in done.stdout.splitlines() if line.strip()]


def _cell(cells: Sequence[str], key: str, *, whole: bool = False) -> str:
    """The value of the first ``key=`` cell after the stamp and type; one word unless ``whole``."""
    for cell in cells[2:]:
        if cell.startswith(f"{key}="):
            value = cell[len(key) + 1 :]
            return value if whole else (value.split() or [""])[0]
    return ""


def _cut(cfg: ModelCompactLiveStateSettings, text: str) -> str:
    limit = cfg.line_max_chars
    return text if len(text) <= limit else f"{text[:limit]}..."


def _active_work(cfg: ModelCompactLiveStateSettings, path: str) -> list[Line]:
    if not path:
        return [
            (
                True,
                f"active-work: UNSET: env var {cfg.active_work_env} names active-work.md; "
                "no default is applied.",
            )
        ]
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [(True, f"active-work: UNREADABLE: {path}")]
    goal: list[Line] = []
    rows: list[str] = []
    in_goal = in_open = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_goal = line.startswith(cfg.goal_zero_heading)
            in_open = line.startswith(cfg.open_items_heading)
            if in_goal:
                goal.append((False, _cut(cfg, line)))
            continue
        if in_goal and line.strip():
            goal.append((False, _cut(cfg, line)))
        elif in_open and _OPEN_ROW.match(line):
            parts = [*line.split(_SEP), *([""] * 8)]
            ident = parts[0].removeprefix("| ")
            rows.append(_cut(cfg, f"{ident} {parts[1]}: {parts[2]} | {parts[7]}"))
    return [
        (True, f"active-work: {path}"),
        *goal,
        (
            True,
            f"active-work: newest {cfg.active_work_rows} open rows (id, goal, decision, state)",
        ),
        *((False, row) for row in rows[-cfg.active_work_rows :]),
    ]


def _lane_unset(cfg: ModelCompactLiveStateSettings) -> Line:
    return (
        True,
        f"inbox: UNSET: env var {cfg.lane_env} names the lane whose inbox to "
        "read; no default is applied.",
    )


def _inbox(
    cfg: ModelCompactLiveStateSettings, rows: list[list[str]], lane: str, since: str
) -> list[Line]:
    if not lane:
        return [_lane_unset(cfg)]
    acked = {_cell(c, "re") for c in rows if c[1].strip() == "ACK"} - {""}
    opened: dict[str, str] = {}
    for cells in rows:
        if cells[1].strip() != "MSG" or cells[0] < since:
            continue
        ident = _cell(cells, "id")
        to = _cell(cells, "to").split(",")
        if ident and (lane in to or "all" in to):
            opened[ident] = f"{ident} from={_cell(cells, 'from')}: {cells[-1]}"
    items = [_cut(cfg, text) for key, text in opened.items() if key not in acked]
    cap = cfg.inbox_cap
    lines: list[Line] = [
        (
            True,
            f"inbox ({lane}): open MSG with no ACK, last {cfg.window_hours}h",
        )
    ]
    if not items:
        lines.append((False, "(none open)"))
    if len(items) > cap:
        lines.append(
            (
                False,
                f"({len(items) - cap} older open items not shown; run the ledger-msg inbox)",
            )
        )
    lines.extend((False, item) for item in items[-cap:])
    return lines


def _rulings(
    cfg: ModelCompactLiveStateSettings, rows: list[list[str]], since: str
) -> list[Line]:
    lines: list[Line] = [
        (
            True,
            f"rulings: last {cfg.window_hours}h (stamp, ticket, the operator's words)",
        )
    ]
    for cells in rows:
        if cells[1].strip() != "RULING" or cells[0] < since:
            continue
        quoted = next((c for c in cells[2:] if c.startswith('"')), "")
        words = quoted or _cell(cells, "question", whole=True) or cells[-1]
        lines.append((False, _cut(cfg, f"{cells[0]} {_cell(cells, 'ticket')} {words}")))
    if len(lines) == 1:
        lines.append((False, "(none)"))
    return lines


class HandlerCompactLiveState:
    """Builds the compact-start lines from the active-work file and the ledger reader node."""

    def handle(
        self, request: ModelCompactLiveStateRequest
    ) -> ModelCompactLiveStateResult:
        """The compact-start lines for one request, in the contract's order."""
        cfg = request.settings
        lines: list[Line] = [(True, "--- live state (compact start) ---")]
        lines += _active_work(cfg, request.active_work_path)
        since = (request.now - timedelta(hours=cfg.window_hours)).strftime(
            _STAMP_FORMAT
        )
        try:
            raw = read_ledger_rows(
                cfg.reader, cfg.window_hours, cfg.reader_kinds, cfg.reader_bound_seconds
            )
        except LedgerRowsUnavailableError as exc:
            lines.append(
                (
                    True,
                    "inbox, rulings: UNREADABLE: the work-ledger reader node did not answer "
                    f"({exc}); the ledger file is not read in its place.",
                )
            )
            if not request.orchestrator_lane:
                lines.append(_lane_unset(cfg))
        else:
            rows = [cells for row in raw if len(cells := row.split(_SEP)) > 2]
            lines += _inbox(cfg, rows, request.orchestrator_lane, since)
            lines += _rulings(cfg, rows, since)
        return ModelCompactLiveStateResult(lines=tuple(lines))
