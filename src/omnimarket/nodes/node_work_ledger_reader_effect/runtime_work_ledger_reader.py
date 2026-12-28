# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_reader_effect``: one read by one named reader.

Prints the query node's verb lines on stdout and one ``READER`` summary line on stderr.
Exit 0: answered within the freshness bound. Exit 1: answered, but stale (the lines are
printed). Exit 3: the reader is not moved; the caller keeps its own read. Exit 69: unreadable;
nothing was read, and the file is not read in its place; also an answer past the contract's
stdout bound with no ``--out`` (reason=answer-over-stdout-bound, nothing printed on stdout).
The ``python -m`` process also exits 69 (reason=caller-gone) once the process that started it has
exited: the caller's own timeout dies with the caller, so nothing else ends the read (OMN-27273).
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.nodes.node_work_ledger_reader_effect.adapters import (
    InMemoryEventSink,
    JournalEventSink,
    build_point_read,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.detail_capture_bound import (
    bound_capture,
    load_contract_section,
    load_detail_capture_settings,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.inbox_rows import (
    inbox_lines_as_rows,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelReaderOverlay,
    ModelReaderRequest,
    ModelReaderResult,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models.model_caller_watch import (
    ModelCallerWatchSettings,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models.model_detail_capture import (
    ModelDetailCaptureSettings,
)
from omnimarket.nodes.node_work_ledger_reader_effect.overlay import (
    load_declared_overlay,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolLedgerPointRead,
    ProtocolReaderEventSink,
)

EXIT = {
    EnumReaderStatus.OK: 0,
    EnumReaderStatus.STALE: 1,
    EnumReaderStatus.NOT_MOVED: 3,
    EnumReaderStatus.UNREADABLE: 69,
}


def watch_caller(caller_pid: int) -> None:
    """End this process with exit 69 once ``caller_pid`` is no longer its parent.

    For the process entry only: it exits the whole interpreter, from a daemon thread, while the
    main thread is still blocked in a read.
    """
    poll_seconds = ModelCallerWatchSettings.model_validate(
        load_contract_section("caller_watch")
    ).poll_seconds

    def watch() -> None:
        while os.getppid() == caller_pid:
            time.sleep(poll_seconds)
        with contextlib.suppress(OSError):  # the caller's end of stderr may be closed
            os.write(2, b"READER status=unreadable reason=caller-gone\n")
        os._exit(EXIT[EnumReaderStatus.UNREADABLE])

    threading.Thread(target=watch, name="caller-watch", daemon=True).start()


def build_sink(
    overlay: ModelReaderOverlay, environ: Mapping[str, str]
) -> ProtocolReaderEventSink:
    path = environ.get(overlay.events.journal_env, "").strip()
    return JournalEventSink(Path(path)) if path else InMemoryEventSink()


def write_bounded_lines(
    lines: Sequence[str], settings: ModelDetailCaptureSettings
) -> bool:
    """Print the verb lines on stdout when they fit the contract's detail capture bound.

    An answer past ``max_bytes`` prints nothing and returns False: a caller never reads a clipped
    head and tail as the whole answer (OMN-27273). ``--out`` is the way to take a long answer.
    """
    with tempfile.TemporaryDirectory(prefix="reader-detail-") as scratch:
        dest = Path(scratch) / "stdout.detail"
        captured = bound_capture(
            (f"{line}\n".encode() for line in lines), dest, settings
        )
        if captured.truncated:
            return False
        sys.stdout.write(dest.read_text(encoding="utf-8"))
        return True


def write_rows_file(lines: Sequence[str], path: Path) -> None:
    """Every row to ``path``, one per line; the file is never bounded."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as out:
        for line in lines:
            out.write(f"{line}\n")


def utc_instant(text: str) -> datetime:
    """An ISO 8601 instant for ``--since`` and ``--until``; a bare time with no zone is refused."""
    try:
        instant = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 instant: {text!r}") from exc
    if instant.tzinfo is None:
        raise argparse.ArgumentTypeError(
            f"an instant names its zone (for example 2026-11-01T00:00:00Z): {text!r}"
        )
    return instant.astimezone(UTC)


#: The rows an inbox fold reads, and the window it reads them over when the read names none (OMN-17427).
INBOX_ROW_KINDS = ("MSG", "ACK", "HOLD", "RELEASE")
INBOX_ROWS_WINDOW_HOURS = 24
#: The point answer's last line when a limit cut it (handler_work_ledger_query, OMN-17427).
LIMIT_LINE = re.compile(r"^  limit \d+ reached: ")


def _inbox_as_rows(
    handler: HandlerWorkLedgerReader,
    result: ModelReaderResult,
    args: argparse.Namespace,
) -> ModelReaderResult:
    """The inbox answer as ledger rows (OMN-17427); the rows of the window when the node's lines carry no stamp."""
    for line in result.lines:
        if LIMIT_LINE.match(line):
            sys.stderr.write(f"inbox-as-rows: {line.strip()}\n")
    rows = inbox_lines_as_rows(result.lines, args.lane)
    if rows is not None:
        return result.model_copy(update={"lines": rows})
    sys.stderr.write(
        "inbox-as-rows: the query node's inbox lines carry no stamp cell; reading the rows of the window\n"
    )
    return handler.handle(
        ModelReaderRequest(
            reader=args.reader,
            query=EnumReaderQuery.ROWS,
            window_hours=args.window_hours or INBOX_ROWS_WINDOW_HOURS,
            kinds=INBOX_ROW_KINDS,
        )
    )


def reader_sender(reader: str, lane: str | None) -> str:
    """The name a reader run gives the ledger-query requests it makes (OMN-27953): the reader, and
    the lane that runs it when there is one, so the lane that asks every minute is read too."""
    lane = (lane or "").strip()
    return f"reader:{reader}@{lane}" if lane else f"reader:{reader}"


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    point_read: ProtocolLedgerPointRead | None = None,
    detail_settings: ModelDetailCaptureSettings | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="node_work_ledger_reader_effect")
    parser.add_argument("--reader", required=True)
    parser.add_argument(
        "--query", required=True, choices=[q.value for q in EnumReaderQuery]
    )
    parser.add_argument("--lane")
    parser.add_argument(
        "--ticket",
        help="an open-rulings read: its ticket; a rows read: keep the rows naming this ticket",
    )
    parser.add_argument("--parity", action="store_true")
    parser.add_argument("--window-hours", type=int)
    parser.add_argument(
        "--limit",
        type=int,
        help=(
            "an inbox read: list at most this many entries, as one page; "
            "a window-digest read: the rows each section prints"
        ),
    )
    parser.add_argument(
        "--repo",
        help="a repo-rows read only: the repository whose rows, with the window's pause rows, are read",
    )
    parser.add_argument(
        "--as-rows",
        action="store_true",
        help=(
            "an inbox read of one lane only: print each open entry as the ledger row an inbox fold reads; "
            "a query node whose lines carry no stamp cell is answered by the rows of the window instead"
        ),
    )
    parser.add_argument(
        "--since",
        type=utc_instant,
        help=(
            "a rows read: the first instant to read (UTC, ISO 8601), at any age; "
            "instead of --window-hours, which the 30 day cap bounds. A ruling-since read: "
            "an earlier start than the lane's newest CLAIM"
        ),
    )
    parser.add_argument(
        "--until",
        type=utc_instant,
        help="a rows read only: the last instant to read (UTC, ISO 8601); needs --since",
    )
    parser.add_argument(
        "--kind",
        action="append",
        default=[],
        help="a rows read only: a ledger row type to keep (repeat for several)",
    )
    parser.add_argument(
        "--row-lane",
        action="append",
        default=[],
        help="a rows read only: keep the rows of this lane (repeat for several)",
    )
    parser.add_argument(
        "--at",
        type=utc_instant,
        help="a ruling-on read only: the ruling's timestamp (UTC, ISO 8601)",
    )
    parser.add_argument(
        "--term",
        help="a rows read only: a case-insensitive text the row's first line holds",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help=(
            "write every row of the answer to this file and print only the row count and the path; "
            "without it, an answer past the contract's stdout bound exits 69. A rows read of "
            "--window-hours taken this way is read in parts (the contract's rows_window_parts)"
        ),
    )
    args = parser.parse_args(argv)
    if args.as_rows and (args.query != EnumReaderQuery.INBOX.value or not args.lane):
        parser.error("--as-rows is for an inbox read of one lane")
    env = os.environ if environ is None else environ
    overlay = load_declared_overlay(env)
    handler = HandlerWorkLedgerReader(
        overlay,
        point_read
        if point_read is not None
        else build_point_read(
            overlay.route, env, sender=reader_sender(args.reader, env.get("ONEX_LANE"))
        ),
        build_sink(overlay, env),
    )
    result = handler.handle(
        ModelReaderRequest(
            reader=args.reader,
            query=EnumReaderQuery(args.query),
            lane=args.lane,
            ticket=args.ticket,
            read_parity=args.parity,
            window_hours=args.window_hours,
            limit=args.limit,
            since=args.since,
            until=args.until,
            at=args.at,
            kinds=tuple(args.kind),
            lanes=tuple(args.row_lane),
            term=args.term,
            repo=args.repo,
            # a long answer is taken to a file; its window is read in parts (OMN-24239)
            in_parts=args.out is not None
            and args.query == EnumReaderQuery.ROWS.value
            and args.window_hours is not None,
        )
    )
    answered = result.status in (EnumReaderStatus.OK, EnumReaderStatus.STALE)
    if args.as_rows and answered:
        result = _inbox_as_rows(handler, result, args)
        answered = result.status in (EnumReaderStatus.OK, EnumReaderStatus.STALE)
    if args.out is not None:
        if answered:
            write_rows_file(result.lines, args.out)
            sys.stdout.write(f"rows={len(result.lines)} path={args.out}\n")
        sys.stderr.write(result.summary() + "\n")
        return EXIT[result.status]
    fits = write_bounded_lines(
        result.lines,
        detail_settings
        if detail_settings is not None
        else load_detail_capture_settings(),
    )
    if not fits:
        sys.stderr.write(
            result.summary().replace(
                f"reason={result.reason}", "reason=answer-over-stdout-bound"
            )
            + " rows="
            + str(len(result.lines))
            + " hint=use --out PATH\n"
        )
        return EXIT[EnumReaderStatus.UNREADABLE]
    sys.stderr.write(result.summary() + "\n")
    return EXIT[result.status]
