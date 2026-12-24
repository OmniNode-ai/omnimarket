# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The report's one command (OMN-28005).

``python -m omnimarket.nodes.node_rsd_arm_outcomes_compute (--rows PATH|- | --ledger-window-hours N [--file-ledger PATH] | --ledger-since STAMP) [--reader NAME] [--covers-from STAMP] [--watcher-state PATH | --pr-facts PATH]
[--receipts PATH] [--reopens PATH] [--now STAMP] [--json]``

``--rows`` is the ledger rows of the window, one line each, as ``node_ledger_rows_loader_effect`` prints them (``-`` is stdin; ``--covers-from`` is then required);
``--ledger-window-hours`` reads them through that loader itself (the bus-fed reader, ``--file-ledger`` the counted fallback it allows, at most 720 hours);
``--ledger-since`` reads a history range from a stamp at any age the store holds (the baseline needs rows from 2026-10-07T23:26:00Z, the contract's history_margin_days before its window starts;
the primary reading needs them from that margin before the intake);
``--history-ledger`` (the live ledger file) and ``--history-archive-glob`` (its archive splits) add the file's rows of that range to a ``--ledger-since`` read, because the bus-fed store
holds a ticket's first CLAIM only from 2026-12-17: a read that stops at the store reports the baseline as covered and finds no ticket in it (OMN-28005);
``--history-cache`` (a directory) keeps the closed days of a ``--ledger-since`` read and asks the store only for the days after them (adapters.history_cache);
a row of a kept day that reaches the store later is not read again, and the report's header names it as not covered;
``--covers-from`` is the earliest instant that read covers (required with ``--rows``; the loader options set it themselves). ``--watcher-state`` is the PR watcher's
state file: its merged and open pull requests are joined to their tickets by title; it holds no check-run facts of a merged pull
request, so ``required_green_at_merge`` and ``reds_after_handoff`` stay unread unless ``--pr-facts`` (a ModelPrSource JSON) names them.
``--receipts`` and ``--reopens`` are ModelReceiptSource and ModelReopenSource JSON. A source not named is unread and prints so.
Exit 0 with the report on stdout; exit 2 for an input that cannot be read, never an empty report. A read through the
loader with a whole day below ``history_min_rows_per_day`` rows is missing history and exits 2 too.
"""

from __future__ import annotations

import argparse
import contextlib
import glob
import io
import json
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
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
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.history_cache import (
    keep_closed_days,
    kept_rows,
    oldest_kept_at,
    open_from,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config,
    read_file,
    read_lines,
    read_stdin,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.handlers.handler_rsd_arm_outcomes import (
    HandlerRsdArmOutcomes,
    parse_rows,
    short_history_days,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    ModelPrFact,
    ModelPrSource,
    ModelReceiptSource,
    ModelReopenSource,
    ModelRowsSource,
    ModelRsdArmOutcomesConfig,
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
_WATCHER_PR_STATES = frozenset({"OPEN", "MERGED", "CLOSED"})


def _stamp(text: str) -> datetime:
    try:
        return datetime.strptime(text, _STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not a UTC stamp such as 2026-12-20T23:26:00Z: {text}"
        ) from exc


def _watcher_source(path: Path, now: datetime) -> ModelPrSource:
    """Pull requests of the watcher's state file: merged ones from ``merges``, open ones from ``prs``, tickets read from the title.

    The watcher keeps every pull request it has seen in ``prs`` with the state GitHub reports (OPEN, MERGED or CLOSED), so only an OPEN record is an open pull request: a MERGED
    one is already in ``merges`` and a CLOSED one was abandoned, and either read as open makes its ticket look unmerged (OMN-28005: 149 merged and 15 closed records read as open
    put the baseline at 206 of 936 tickets merged instead of 254). A record whose state is none of the three is refused, never read as open.
    """
    state: dict[str, Any] = json.loads(read_file(path))
    facts: list[ModelPrFact] = []
    seen: set[str] = set()
    for key, record in state.get("merges", {}).items():
        tickets = tuple(dict.fromkeys(_TICKET_RE.findall(record.get("title", ""))))
        if tickets and record.get("merged_at"):
            seen.add(key)
            facts.append(
                ModelPrFact(
                    repository=record["repo"],
                    number=record["number"],
                    tickets=tickets,
                    merged_at=_stamp(record["merged_at"]),
                )
            )
    for key, record in state.get("prs", {}).items():
        pr = record.get("facts", {})
        pr_state = pr.get("state")
        if pr_state not in _WATCHER_PR_STATES:
            raise ValueError(
                f"watcher record {key} has state {pr_state!r}, not one of {sorted(_WATCHER_PR_STATES)}: it is never read as open"
            )
        tickets = tuple(dict.fromkeys(_TICKET_RE.findall(pr.get("title", ""))))
        if not (tickets and pr.get("repo") and pr.get("number")) or key in seen:
            continue
        if pr_state == "OPEN":
            facts.append(
                ModelPrFact(repository=pr["repo"], number=pr["number"], tickets=tickets)
            )
        elif pr_state == "MERGED" and pr.get("merged_at"):
            facts.append(  # merged and not yet in the watcher's merges: a merge all the same
                ModelPrFact(
                    repository=pr["repo"],
                    number=pr["number"],
                    tickets=tickets,
                    merged_at=_stamp(pr["merged_at"]),
                )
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


_ROW_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \| [A-Z]")


def _history_lines(
    live: str | None, archive_glob: str | None, since: datetime
) -> list[str]:
    """The ledger rows of the file ledger (its archive splits first, then the live file) from ``since``, one line each. A named file that does not exist is an error:
    history that was asked for and not read must never read as no history."""
    paths = sorted(Path(p) for p in glob.glob(archive_glob)) if archive_glob else []
    if archive_glob and not paths:
        raise FileNotFoundError(
            f"--history-archive-glob {archive_glob} matches no file"
        )
    if live:
        paths.append(Path(live))
    floor = since.strftime(_STAMP_FORMAT)
    out: list[str] = []
    for path in paths:
        out += [
            line
            for line in read_lines(path)
            if _ROW_PREFIX.match(line) and line[:20] >= floor
        ]
    return out


def _loader_read(
    reader: str, window: list[str], file_ledger: str | None = None
) -> tuple[str, str]:
    """One read through the loader's own command: its stdout is the rows and its exit says which source answered."""
    argv = ["--reader", reader, *window]
    if file_ledger:
        argv += ["--file-ledger", file_ledger]
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = rows_loader_main(argv)
    if code not in (EXIT_NODE, EXIT_FILE_FALLBACK):
        raise ValueError(
            f"the ledger rows loader answered exit {code}: no source answered, and an unread ledger is never an empty report"
        )
    return captured.getvalue(), "node" if code == EXIT_NODE else "file-fallback"


def _cached_read(
    args: argparse.Namespace, now: datetime, config: ModelRsdArmOutcomesConfig
) -> tuple[str, str]:
    """The rows of a ``--ledger-since`` read: the days kept on this host, then the store's, a part at a time, each closed day kept as soon as its part is read."""
    since: datetime = args.ledger_since
    settle = config.history_cache_settle_days
    lines, start, kept_days = kept_rows(args.history_cache, since, now, settle)
    read_from = start.strftime(_STAMP_FORMAT)
    if kept_days:
        first_day = since.astimezone(UTC).date()
        last_day = first_day + timedelta(days=kept_days - 1)
        read_at = oldest_kept_at(args.history_cache, since, kept_days)
        note = (
            f", {len(lines)} rows of {kept_days} closed days kept on this host ({first_day} to {last_day}) "
            f"and the store read from {read_from}; NOT COVERED: a row stamped on a kept day that reached the store "
            f"after the run of {read_at.strftime(_STAMP_FORMAT)} is not in this report"
        )
    else:
        note = f", 0 closed days kept on this host and the store read from {read_from}"
    opened = open_from(now, settle)
    while start < opened:
        day = datetime.combine(start.date(), time(), tzinfo=UTC)
        end = min(day + timedelta(days=config.history_cache_part_days), opened)
        window = [
            "--since",
            start.strftime(_STAMP_FORMAT),
            "--until",
            (end - timedelta(seconds=1)).strftime(_STAMP_FORMAT),
        ]
        part = _loader_read(args.reader, window)[0].splitlines()
        keep_closed_days(
            args.history_cache,
            since,
            start,
            part,
            now,
            settle,
            config.history_min_rows_per_day,
        )
        lines += part
        start = end
    text, _source = _loader_read(
        args.reader, ["--since", start.strftime(_STAMP_FORMAT)]
    )
    return "".join(f"{line}\n" for line in [*lines, *text.splitlines()]), note


def _wall_clock() -> datetime:
    return datetime.now(UTC)


def _loader_rows(args: argparse.Namespace, now: datetime) -> tuple[str, datetime, str]:
    """The rows of the window through the loader's own command: its stdout is the rows and its exit says which source answered."""
    source = "node"
    note = ""
    if args.history_cache and args.ledger_since:
        # A read through the cache asks with --since only, which the loader answers from the store alone.
        # a --now ahead of the clock must not close a day that is still taking rows
        text, note = _cached_read(
            args,
            min(now, _wall_clock()),
            load_rsd_arm_outcomes_config(CONTRACT_PATH),
        )
    else:
        text, source = _loader_read(
            args.reader,
            ["--since", args.ledger_since.strftime(_STAMP_FORMAT)]
            if args.ledger_since
            else ["--window-hours", str(args.ledger_window_hours)],
            None if args.ledger_since else args.file_ledger,
        )
    span = (
        f"since {args.ledger_since.strftime(_STAMP_FORMAT)}"
        if args.ledger_since
        else f"last {args.ledger_window_hours}h"
    )
    basis = f"ledger rows through node_ledger_rows_loader_effect reader {args.reader}, {span}, source {source}{note}"
    if args.history_ledger or args.history_archive_glob:
        # the store's rows and the file's are the same lines where they overlap: the union keeps one of each, so no CLAIM is counted twice
        history = _history_lines(
            args.history_ledger, args.history_archive_glob, args.ledger_since
        )
        merged = dict.fromkeys([*history, *text.splitlines()])
        text = "\n".join(merged) + "\n"
        basis += f" plus {len(history)} file ledger rows of the same range"
    covers = (
        args.covers_from
        or args.ledger_since
        or now - timedelta(hours=args.ledger_window_hours)
    )
    return text, covers, basis


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", help="ledger rows, one line each; - reads stdin")
    parser.add_argument("--ledger-window-hours", type=int)
    parser.add_argument("--ledger-since", type=_stamp)
    parser.add_argument("--reader", default="rsd-arm-outcomes")
    parser.add_argument("--file-ledger")
    parser.add_argument("--history-ledger")
    parser.add_argument("--history-archive-glob")
    parser.add_argument("--covers-from", type=_stamp)
    parser.add_argument(
        "--history-cache",
        type=Path,
        help="a directory of the closed days of --ledger-since reads: a read asks the store only for the days it lacks",
    )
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
    if (args.history_ledger or args.history_archive_glob) and args.ledger_since is None:
        parser.error(
            "--history-ledger and --history-archive-glob add to a --ledger-since read"
        )
    if args.history_cache and args.ledger_since is None:
        parser.error("--history-cache keeps the days of a --ledger-since read")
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
        config = load_rsd_arm_outcomes_config(CONTRACT_PATH)
        if args.rows is None:
            floor = config.history_min_rows_per_day
            if short := short_history_days(rows, covers_from, now, floor):
                sys.stderr.write(
                    f"ledger history is missing: {len(short)} whole days from {short[0]} to {short[-1]} hold "
                    f"fewer than {floor} rows each; no report over missing history\n"
                )
                return 2
        pull_requests = (
            ModelPrSource.model_validate_json(read_file(args.pr_facts))
            if args.pr_facts
            else _watcher_source(args.watcher_state, now)
            if args.watcher_state
            else None
        )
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
