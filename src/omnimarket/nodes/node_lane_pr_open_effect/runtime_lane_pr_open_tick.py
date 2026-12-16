# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lane_pr_open_effect.runtime_lane_pr_open_tick [--probe]`` (OMN-27013).

The host installer's tick form of the lane PR opener. One pass reads the last 48 hours of ledger rows
through the ledger reader node (never the ledger file) and picks the rows that name a branch with no pull
request: TERMINAL rows with ``outcome=needs-pr-open`` or ``pr-state=unknown`` and MSG rows with
``needs=pr-open``, each with ``repo=``, ``branch=`` and ``body=`` cells. A row whose repo and branch already
have a PR in any state, or whose body file is unreadable on this host, is answered and skipped; every other
row goes to ``HandlerLanePrOpen``. Each row is answered once: an ACK (opened, already open, skipped) or a
FRICTION row (the opener refused or failed, with its output, so a PR-DUPLICATE-REFUSED names the overlapping
PRs once). A row already answered by this tick's lane is not answered again.

``--probe`` loads the settings and prints ``PROBE ok``: it reads no row and writes nothing.
``--omni-home`` and ``--state-dir`` are the installer's tick arguments. Exit codes: 0 the pass ran,
1 a read or an append failed, 3 a deployment fact (the host name or the bus append command) is missing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.ledger_append_via_node import append_row_via_bus
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_via_node
from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_lane_pr_open_effect.handlers.handler_lane_pr_open import (
    HandlerLanePrOpen,
    row_cells,
)
from omnimarket.nodes.node_lane_pr_open_effect.models import (
    EnumLanePrOpenOutcome,
    ModelLanePrOpenRequest,
    ModelLanePrOpenResult,
)

TICK_LANE = "lane-pr-open-tick"
WINDOW_HOURS = 48
#: The ticket that owns the tick; a FRICTION row names an existing ticket and a cost.
OWNER_TICKET = "OMN-27013"
LEDGER_READER_ENV = "ONEX_LEDGER_HOST_NAME"
BUS_APPEND_COMMAND_ENV = "ONEX_LEDGER_BUS_APPEND_COMMAND"
_SEPARATOR = " | "
_ANSWERED = (EnumLanePrOpenOutcome.OPENED, EnumLanePrOpenOutcome.ALREADY_OPEN)


@dataclass(frozen=True)
class TickReport:
    opened: int
    skipped: int
    failed: int


def _row_id(raw: str, kind: str, cells: Mapping[str, str]) -> str:
    """The id an answer's ``re=`` names: a MSG's own id, else ``<timestamp>-<lane>``."""
    if cells.get("id"):
        return cells["id"]
    stamp = raw.split(_SEPARATOR, 1)[0].strip()
    return f"{stamp}-{cells.get('lane') or cells.get('from', kind)}"


def _wants_pr(kind: str, cells: Mapping[str, str]) -> bool:
    if kind == "TERMINAL":
        return (
            cells.get("outcome") == "needs-pr-open"
            or cells.get("pr-state") == "unknown"
        )
    return kind == "MSG" and cells.get("needs") == "pr-open"


def _as_msg(raw: str, kind: str, cells: Mapping[str, str]) -> str:
    """The row as the handler reads it: a needs=pr-open MSG with the repo, branch, body and ticket cells."""
    if kind == "MSG":
        return raw
    parts = ["needs=pr-open"] + [
        f"{key}={cells[key]}"
        for key in ("repo", "branch", "body", "ticket", "base", "title")
        if cells.get(key)
    ]
    stamp = raw.split(_SEPARATOR, 1)[0].strip()
    return _SEPARATOR.join([stamp, "MSG", *parts, "from the lane closeout"])


def _answer_row(
    *,
    now: datetime,
    re_id: str,
    to: str,
    cells: Mapping[str, str],
    result: ModelLanePrOpenResult | None,
    note: str,
) -> str:
    stamp = now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    subject = f"{cells.get('repo', '')}#{cells.get('branch', '')}"
    detail = " ".join(note.split())[:300]
    if result is not None and result.outcome in _ANSWERED:
        return _SEPARATOR.join([
            stamp, "ACK", f"from={TICK_LANE}", f"id={stamp}-{TICK_LANE}", f"to={to}",
            f"re={re_id}", f"ticket={OWNER_TICKET}", f"{subject}: {result.outcome.value}",
        ])  # fmt: skip
    if result is None:
        return _SEPARATOR.join([
            stamp, "ACK", f"from={TICK_LANE}", f"id={stamp}-{TICK_LANE}", f"to={to}",
            f"re={re_id}", f"ticket={OWNER_TICKET}", f"{subject}: skipped, {detail}",
        ])  # fmt: skip
    return _SEPARATOR.join([
        stamp, "FRICTION", f"lane={TICK_LANE}", f"existing={OWNER_TICKET}",
        "cost=~0.01 lane-hours of a lane that must be re-dispatched", f"re={re_id}", f"to={to}",
        f"{subject}: {result.outcome.value}: {result.detail or detail}",
    ])  # fmt: skip


def run_tick(
    *,
    rows: Sequence[str],
    pr_exists: Callable[[str, str], bool],
    open_pr: Callable[[str], ModelLanePrOpenResult],
    append: Callable[[str], str],
    now: datetime,
) -> TickReport:
    """One pass over ``rows``; ``append`` returns an error text, empty when the row landed."""
    answered: set[str] = set()
    for raw in rows:
        kind, cells = row_cells(raw)
        if kind in ("ACK", "FRICTION") and TICK_LANE in raw and cells.get("re"):
            answered.add(cells["re"])
    opened = skipped = failed = 0
    seen: set[tuple[str, str]] = set()
    for raw in rows:
        kind, cells = row_cells(raw)
        if not _wants_pr(kind, cells):
            continue
        re_id = _row_id(raw, kind, cells)
        repo, branch, body = (cells.get(k, "") for k in ("repo", "branch", "body"))
        if re_id in answered or (repo, branch) in seen:
            continue
        seen.add((repo, branch))
        to = cells.get("lane") or cells.get("from", "orchestrator")
        result: ModelLanePrOpenResult | None = None
        note = ""
        if not (repo and branch and body):
            note = "the row names no repo, branch or body"
        elif pr_exists(repo, branch):
            note = "a PR for this repo and branch exists already"
        elif not Path(body).is_file():
            note = f"body file {body} is not readable on this host"
        else:
            result = open_pr(_as_msg(raw, kind, cells))
        if result is None:
            skipped += 1
        elif result.outcome == EnumLanePrOpenOutcome.OPENED:
            opened += 1
        elif result.outcome == EnumLanePrOpenOutcome.ALREADY_OPEN:
            skipped += 1
        else:
            failed += 1
        error = append(
            _answer_row(
                now=now, re_id=re_id, to=to, cells=cells, result=result, note=note
            )
        )
        if error:
            sys.stderr.write(f"answer to {re_id} not appended: {error}\n")
            failed += 1
    return TickReport(opened=opened, skipped=skipped, failed=failed)


def scm_pr_exists(repo: str, branch: str, onex: Sequence[str] = ("onex",)) -> bool:
    """True when ``onex scm`` lists a PR (open) or a merged head for the branch; an unread answer raises."""
    for verb, extra in (
        ("pr-list", ["--limit", "300"]),
        ("pr-heads", ["--branch", branch]),
    ):
        done = subprocess.run(
            [*onex, "scm", verb, repo, "--bus-lane", "dev", *extra],
            capture_output=True, text=True, timeout=600, check=False,
        )  # fmt: skip
        if done.returncode != 0:
            raise RuntimeError(f"{verb} rc={done.returncode}: {done.stderr[-300:]}")
        line = next(
            (ln for ln in reversed(done.stdout.splitlines()) if ln.startswith("{")), ""
        )
        if f'"{branch}"' in line and branch in json.dumps(
            json.loads(line).get("result", {})
        ):
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lane-pr-open-tick", description=__doc__)
    parser.add_argument("--omni-home", default="")
    parser.add_argument("--state-dir", default="")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    environ = dict(process_environment())
    host = environ.get(LEDGER_READER_ENV, "").strip()
    if args.probe:
        sys.stdout.write("PROBE ok\n")
        return 0
    if not host or not environ.get(BUS_APPEND_COMMAND_ENV, "").strip():
        sys.stderr.write(
            f"{LEDGER_READER_ENV} and {BUS_APPEND_COMMAND_ENV} must be set\n"
        )
        return 3
    try:
        rows = read_ledger_rows_via_node(host, WINDOW_HOURS)
    except LedgerRowsUnreadableError as exc:
        sys.stderr.write(f"ledger rows unreadable: {exc}\n")
        return 1
    handler = HandlerLanePrOpen(ModelONEXContainer())

    def append(row: str) -> str:
        ok, message = append_row_via_bus(
            row, lane=TICK_LANE, request_id=uuid.uuid5(uuid.NAMESPACE_URL, f"onex:{TICK_LANE}:{row}"),
            command_env=BUS_APPEND_COMMAND_ENV, environ=environ,
        )  # fmt: skip
        return "" if ok else message

    report = run_tick(
        rows=rows,
        pr_exists=scm_pr_exists,
        open_pr=lambda raw: asyncio.run(
            handler.handle(ModelLanePrOpenRequest(raw_row=raw))
        ),
        append=append,
        now=datetime.now(UTC),
    )
    sys.stdout.write(json.dumps(report.__dict__) + "\n")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
