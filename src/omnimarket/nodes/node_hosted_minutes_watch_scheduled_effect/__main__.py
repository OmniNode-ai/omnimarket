# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one scheduled hosted minutes watch and print its run line."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from datetime import date

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError

from .container.container_hosted_minutes_watch_scheduled_effect import (
    build_handler_hosted_minutes_watch_scheduled,
)
from .models import ModelHostedMinutesScheduledRequest


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    day = date.fromisoformat(args[0]) if args else None
    try:
        result = build_handler_hosted_minutes_watch_scheduled().handle(
            ModelHostedMinutesScheduledRequest(day=day)
        )
    except (NodeOverlayError, RuntimeError, ValueError) as exc:
        sys.stderr.write(f"hosted-minutes-watch: run failed: {exc}\n")
        return 2
    sys.stdout.write(result.run_line + "\n")
    ok = result.ledger_written and result.alert in {"none", "sent", "already-sent"}
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
