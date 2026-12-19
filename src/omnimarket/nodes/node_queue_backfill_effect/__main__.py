# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fill empty-queue branch entry: facts JSON on stdin, queue path and optional --tracker."""

from __future__ import annotations

import sys

from omnimarket.nodes.node_queue_backfill_effect.cli import run
from omnimarket.nodes.node_queue_backfill_effect.handlers.handler_queue_backfill_append import (
    HandlerQueueBackfillAppend,
)


def main(argv: list[str]) -> int:
    return run(argv, sys.stdin, sys.stdout, sys.stderr, HandlerQueueBackfillAppend())


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
