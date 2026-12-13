# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fill empty-queue branch entry: facts JSON on stdin, queue path as the argument."""

from __future__ import annotations

import sys

from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)
from omnimarket.nodes.node_queue_backfill_effect.handlers.handler_queue_backfill_append import (
    HandlerQueueBackfillAppend,
)
from omnimarket.nodes.node_queue_backfill_effect.models.model_queue_backfill_append import (
    ModelQueueBackfillAppendRequest,
)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write(
            "usage: python -m omnimarket.nodes.node_queue_backfill_effect <queue-file> < facts.json\n"
        )
        return 2
    request = ModelQueueBackfillAppendRequest(
        queue_path=argv[1],
        facts=ModelQueueBackfillRequest.model_validate_json(sys.stdin.read()),
    )
    result = HandlerQueueBackfillAppend().handle(request)
    for line in result.printed:
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
