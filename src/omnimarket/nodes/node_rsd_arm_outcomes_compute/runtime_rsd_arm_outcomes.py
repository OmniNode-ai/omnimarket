# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The report's one command (OMN-28005).

``python -m omnimarket.nodes.node_rsd_arm_outcomes_compute (--rows PATH|- | --ledger-window-hours N [--file-ledger PATH] | --ledger-since STAMP) [--reader NAME] [--covers-from STAMP] [--watcher-state PATH | --pr-facts PATH]
[--receipts PATH] [--reopens PATH] [--now STAMP] [--json]``

``--rows`` is the ledger rows of the window, one line each, as ``node_ledger_rows_loader_effect`` prints them (``-`` is stdin; ``--covers-from`` is then required);
``--ledger-window-hours`` reads them through that loader itself (the bus-fed reader, ``--file-ledger`` the counted fallback it allows, at most 720 hours);
``--ledger-since`` reads a history range from a stamp at any age the store holds (the baseline needs rows from 2026-11-22T23:26:00Z, 14 days before its window;
the primary reading needs them from 14 days before the intake);
``--covers-from`` is the earliest instant that read covers (required with ``--rows``; the loader options set it themselves). ``--watcher-state`` is the PR watcher's
state file: its merged and open pull requests are joined to their tickets by title; it holds no check-run facts of a merged pull
request, so ``required_green_at_merge`` and ``reds_after_handoff`` stay unread unless ``--pr-facts`` (a ModelPrSource JSON) names them.
``--receipts`` and ``--reopens`` are ModelReceiptSource and ModelReopenSource JSON. A source not named is unread and prints so.
Exit 0 with the report on stdout; exit 2 for an input that cannot be read, never an empty report.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from omnimarket.nodes.node_ledger_rows_loader_effect.runtime_rows_loader import (
    EXIT_FILE_FALLBACK,
    EXIT_NODE,
)
from omnimarket.nodes.node_ledger_rows_loader_effect.runtime_rows_loader import (
    main as rows_loader_main,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config,
    read_file,
    read_stdin,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.handler_rsd_arm_outcomes import (
    HandlerRsdArmOutcomes,
    parse_rows,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    ModelPrFact,
    ModelPrSource,
    ModelReceiptSource,
    ModelReopenSource,
    ModelRowsSource,
    ModelRsdArmOutcomesRequest,
)

CONTRACT_PATH = Path(
    str(
        files("omnimarket.nodes.node_rsd_arm_outcomes_compute").joinpath(
            "contract.yaml"
        )
    )
)
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_TICKET_RE = re.compile(r"OMN-[0-9]+")


def _stamp(text: str) -> datetime:
    try:
        return datetime.strptime(text, _STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not a UTC stamp such as 2026-12-20T23:26:00Z: {text}"
        ) from exc


def _watcher_source(path: Path, now: datetime) -> ModelPrSource:
    """Pull requests of the watcher's state file: merged ones from ``merges``, open ones from ``prs``, tickets read from the title."""
    state: dict[str, Any] = json.loads(read_file(path))
    facts: list[ModelPrFact] = []
    for record in state.get("merges", {}).values():
        tickets = tuple(dict.fromkeys(_TICKET_RE.findall(record.get("title", ""))))
        if tickets and record.get("merged_at"):
            facts.append(
                ModelPrFact(
                    repository=record["repo"],
                    number=record["number"],
                    tickets=tickets,
                    merged_at=_stamp(record["merged_at"]),
                )
            )
    for record in state.get("prs", {}).values():
        pr = record.get("facts", {})
        tickets = tuple(dict.fromkeys(_TICKET_RE.findall(pr.get("title", ""))))
        if tickets and pr.get("repo") and pr.get("number"):
            facts.append(
                ModelPrFact(repository=pr["repo"], number=pr["number"], tickets=tickets)
            )
    read_at = _stamp(state["last_tick"]) if state.get("last_tick") else now
    merged = [
        r["merged_at"] for r in state.get("merges", {}).values() if r.get("merged_at")
    ]
    return ModelPrSource(
        covers_from=_stamp(min(merged)) if merged else None,
        read_at=read_at,
        basis=f"PR watcher state {path.name}, last tick {read_at:%Y-%m-%dT%H:%M:%SZ}",
        pull_requests=tuple(facts),
    )


def _loader_rows(args: argparse.Namespace, now: datetime) -> tuple[str, datetime, str]:
    """The rows of the window through the loader's own command: its stdout is the rows and its exit says which source answered."""
    argv = ["--reader", args.reader]
    argv += (
        ["--since", args.ledger_since.strftime(_STAMP_FORMAT)]
        if args.ledger_since
        else ["--window-hours", str(args.ledger_window_hours)]
    )
    if args.file_ledger and not args.ledger_since:
        argv += ["--file-ledger", args.file_ledger]
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = rows_loader_main(argv)
    if code not in (EXIT_NODE, EXIT_FILE_FALLBACK):
        raise ValueError(
            f"the ledger rows loader answered exit {code}: no source answered, and an unread ledger is never an empty report"
        )
    source = "node" if code == EXIT_NODE else "file-fallback"
    span = (
        f"since {args.ledger_since.strftime(_STAMP_FORMAT)}"
        if args.ledger_since
        else f"last {args.ledger_window_hours}h"
    )
    basis = f"ledger rows through node_ledger_rows_loader_effect reader {args.reader}, {span}, source {source}"
    covers = (
        args.covers_from
        or args.ledger_since
        or now - timedelta(hours=args.ledger_window_hours)
    )
    return captured.getvalue(), covers, basis


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", help="ledger rows, one line each; - reads stdin")
    parser.add_argument("--ledger-window-hours", type=int)
    parser.add_argument("--ledger-since", type=_stamp)
    parser.add_argument("--reader", default="rsd-arm-outcomes")
    parser.add_argument("--file-ledger")
    parser.add_argument("--covers-from", type=_stamp)
    parser.add_argument("--watcher-state", type=Path)
    parser.add_argument("--pr-facts", type=Path)
    parser.add_argument("--receipts", type=Path)
    parser.add_argument("--reopens", type=Path)
    parser.add_argument("--now", type=_stamp)
    parser.add_argument(
        "--installed-at",
        type=_stamp,
        help="override the contract's recorded install instant (a dry run; the report prints it)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(None if argv is None else list(argv))
    if (
        sum(
            v is not None
            for v in (args.rows, args.ledger_window_hours, args.ledger_since)
        )
        != 1
    ):
        parser.error(
            "name exactly one of --rows, --ledger-window-hours or --ledger-since"
        )
    if args.rows is not None and args.covers_from is None:
        parser.error(
            "--rows needs --covers-from: the node never guesses how far back the rows read"
        )
    now = args.now or datetime.now(UTC).replace(microsecond=0)
    try:
        if args.rows is None:
            text, covers_from, basis = _loader_rows(args, now)
        else:
            text = read_stdin() if args.rows == "-" else read_file(Path(args.rows))
            covers_from = args.covers_from
            basis = (
                "ledger rows on stdin"
                if args.rows == "-"
                else f"ledger rows {Path(args.rows).name}"
            )
        lines = tuple(text.splitlines())
        rows = parse_rows(lines)
        if not rows:
            sys.stderr.write(
                "no ledger row could be read; an unread ledger is never an empty report\n"
            )
            return 2
        pull_requests = (
            ModelPrSource.model_validate_json(read_file(args.pr_facts))
            if args.pr_facts
            else _watcher_source(args.watcher_state, now)
            if args.watcher_state
            else None
        )
        config = load_rsd_arm_outcomes_config(CONTRACT_PATH)
        if args.installed_at:
            config = config.model_copy(update={"installed_at": args.installed_at})
        request = ModelRsdArmOutcomesRequest(
            now=now,
            config=config,
            rows=ModelRowsSource(
                read_at=now,
                basis=basis,
                covers_from=covers_from or rows[0].at,
                rows=lines,
            ),
            pull_requests=pull_requests,
            receipts=ModelReceiptSource.model_validate_json(read_file(args.receipts))
            if args.receipts
            else None,
            reopens=ModelReopenSource.model_validate_json(read_file(args.reopens))
            if args.reopens
            else None,
        )
    except (OSError, ValueError, KeyError, ValidationError) as exc:
        sys.stderr.write(
            f"cannot read an input: {type(exc).__name__}: {str(exc)[:300]}\n"
        )
        return 2
    handler = HandlerRsdArmOutcomes()
    result = handler.handle(request)
    sys.stdout.write(
        (result.model_dump_json(indent=2) if args.json else "\n".join(result.lines))
        + "\n"
    )
    return 0
