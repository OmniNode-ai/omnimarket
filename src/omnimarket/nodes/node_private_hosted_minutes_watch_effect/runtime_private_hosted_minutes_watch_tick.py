# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Registry module tick main for the private hosted minutes watch (OMN-27659).

    python -m omnimarket.nodes.node_private_hosted_minutes_watch_effect.runtime_private_hosted_minutes_watch_tick --omni-home <root> --state-dir <dir>

The host installer renders the unit as that command every hour and at load. One run checks the UTC day before (the watch keeps one
record per day, so a repeat run neither alerts nor appends twice) and writes ``last-run.json`` in the unit's state directory: the run
line of the scheduled job. ``--probe`` exits 0 after one status line without loading an overlay or touching a file. Exit 0: the row is
written and any alert was sent or not due. 1: a row or an alert is undone. 2: the overlay or the billing read was refused.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)

from .container import container_private_hosted_minutes_watch_effect as container
from .handlers import HandlerPrivateHostedMinutesWatch
from .models import ModelHostedMinutesWatchRequest

PROBE_STATUS = "probe_ok"
EXIT_OK, EXIT_UNDONE, EXIT_REFUSED = 0, 1, 2
WATCH_STATE = "watch"


def build_handler() -> HandlerPrivateHostedMinutesWatch:
    return container.build_handler_private_hosted_minutes_watch()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_private_hosted_minutes_watch_effect.runtime_private_hosted_minutes_watch_tick",
        description="One pass of the private hosted minutes watch for the UTC day before",
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="Start check: exit 0 and print one status line without loading an overlay or writing a file",
    )
    parser.add_argument("--org", default="OmniNode-ai")
    add_tick_arguments(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": PROBE_STATUS}, sort_keys=True) + "\n")
        return EXIT_OK
    state_dir: Path = (
        args.state_dir or Path.home() / ".local/state/omni/private-hosted-minutes-watch"
    )
    day = datetime.now(UTC).date() - timedelta(days=1)
    try:
        result = build_handler().handle(
            ModelHostedMinutesWatchRequest(
                org=args.org, day=day, state_dir=state_dir / WATCH_STATE
            )
        )
    except (ValidationError, ValueError, RuntimeError) as exc:
        line: dict[str, object] = {"status": "refused", "detail": str(exc)}
        write_tick_heartbeat(args.state_dir, code=EXIT_REFUSED, line=line)
        sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
        return EXIT_REFUSED
    done = result.ledger_written and result.alert in {"none", "sent", "already-sent"}
    line = {
        "status": "ok" if done else "undone",
        "day": result.day.isoformat(),
        "alert": result.alert,
        "ledger_written": result.ledger_written,
        "private_month_minutes": result.private_month_minutes,
        "included_minutes": result.included_minutes,
    }
    code = EXIT_OK if done else EXIT_UNDONE
    write_tick_heartbeat(args.state_dir, code=code, line=line)
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
