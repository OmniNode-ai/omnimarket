# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The producers' one command (OMN-28005, the plan's T3 and T4).

``python -m omnimarket.nodes.node_rsd_arm_facts_compute --watcher-state PATH (--rows PATH ... | --ledger-since STAMP) --rows-covers-from STAMP
[--history PATH] [--pr-facts-out PATH] [--reopens-out PATH] [--sample N] [--now STAMP] [--json]``

``--watcher-state`` is the PR watcher's state file (its merges, open pull requests, last head check reads and base-branch protection).
``--rows`` is one or more ledger files (the live file and its archive splits); their hand-off and hand-merge rows are read, any other row is skipped, and
``--rows-covers-from`` is the earliest instant they cover (required: the node never guesses how far back rows read, and a pull request merged before it has
unread reds after hand-off). ``--ledger-since`` reads the same rows through ``node_ledger_rows_loader_effect`` and covers from that stamp.
``--history`` is a ticket history file (``ModelTicketHistory`` JSON): the recorded state changes of the tickets the reopen read covers. Without it the
reopen source is not written. ``--pr-facts-out`` and ``--reopens-out`` write the two files the outcomes node reads with ``--pr-facts`` and ``--reopens``.
Exit 0 with the summary and the sample classifications on stdout; exit 2 for an input that cannot be read, never an empty output.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from omnimarket.nodes.node_ledger_rows_loader_effect.runtime_rows_loader import (
    EXIT_FILE_FALLBACK,
    EXIT_NODE,
)
from omnimarket.nodes.node_ledger_rows_loader_effect.runtime_rows_loader import (
    main as rows_loader_main,
)
from omnimarket.nodes.node_rsd_arm_facts_compute.adapters.readers import (
    parse_stamp,
    read_history,
    read_json,
    read_text,
    watcher_facts,
)
from omnimarket.nodes.node_rsd_arm_facts_compute.handlers.handler_rsd_arm_facts import (
    HandlerRsdArmFacts,
)
from omnimarket.nodes.node_rsd_arm_facts_compute.models.model_rsd_arm_facts import (
    ModelRsdArmFactsRequest,
)


def _stamp(text: str) -> datetime:
    try:
        return parse_stamp(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not a UTC stamp such as 2026-12-20T23:26:00Z: {text}"
        ) from exc


def _loader_rows(since: datetime, reader: str) -> tuple[str, ...]:
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        code = rows_loader_main(
            ["--reader", reader, "--since", since.strftime("%Y-%m-%dT%H:%M:%SZ")]
        )
    if code not in (EXIT_NODE, EXIT_FILE_FALLBACK):
        raise ValueError(
            f"the ledger rows loader answered exit {code}: no source answered, and unread rows are never no rows"
        )
    return tuple(captured.getvalue().splitlines())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watcher-state", type=Path, required=True)
    parser.add_argument("--rows", type=Path, action="append", default=[])
    parser.add_argument("--ledger-since", type=_stamp)
    parser.add_argument("--reader", default="rsd-arm-facts")
    parser.add_argument("--rows-covers-from", type=_stamp)
    parser.add_argument("--history", type=Path)
    parser.add_argument("--pr-facts-out", type=Path)
    parser.add_argument("--reopens-out", type=Path)
    parser.add_argument("--sample", type=int, default=20)
    parser.add_argument("--now", type=_stamp)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(None if argv is None else list(argv))
    if bool(args.rows) == (args.ledger_since is not None):
        parser.error(
            "name the ledger rows by --rows (one or more files) or by --ledger-since"
        )
    if args.rows and args.rows_covers_from is None:
        parser.error(
            "--rows needs --rows-covers-from: the node never guesses how far back the rows read"
        )
    if args.reopens_out and not args.history:
        parser.error(
            "--reopens-out needs --history: a reopen nobody read is never written as none"
        )
    now = args.now or datetime.now(UTC).replace(microsecond=0)
    try:
        state = read_json(args.watcher_state)
        read_at, merged, open_prs, checks, protections = watcher_facts(state, now)
        rows = (
            tuple(line for path in args.rows for line in read_text(path).splitlines())
            if args.rows
            else _loader_rows(args.ledger_since, args.reader)
        )
        request = ModelRsdArmFactsRequest(
            now=now,
            watcher_read_at=read_at,
            watcher_basis=f"PR watcher state {args.watcher_state.name}, last tick {read_at:%Y-%m-%dT%H:%M:%SZ}",
            merged=merged,
            open_prs=open_prs,
            checks=checks,
            protections=protections,
            rows=rows,
            rows_covers_from=args.rows_covers_from or args.ledger_since,
            history=read_history(args.history) if args.history else None,
            sample_size=args.sample,
        )
        handler = HandlerRsdArmFacts()
        result = handler.handle(request)
        if args.pr_facts_out:
            args.pr_facts_out.write_text(
                result.pull_requests.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
        if args.reopens_out and result.reopens is not None:
            args.reopens_out.write_text(
                result.reopens.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )
    except (OSError, ValueError, KeyError, IndexError, ValidationError) as exc:
        sys.stderr.write(
            f"cannot read an input: {type(exc).__name__}: {str(exc)[:300]}\n"
        )
        return 2
    sys.stdout.write(
        (result.model_dump_json(indent=2) if args.json else "\n".join(result.lines))
        + "\n"
    )
    return 0
