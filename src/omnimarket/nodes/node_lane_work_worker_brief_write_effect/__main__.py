# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lane_work_worker_brief_write_effect``: write one worker brief from stdin.

Reads one ``ModelWorkerBriefWriteRequest`` as JSON on stdin and prints the
``ModelWorkerBriefWriteResult`` as JSON on stdout. Exit 0 on a written brief, 2 when
the request does not parse or its text does not match its digest.
"""

from __future__ import annotations

import sys

from pydantic import ValidationError

from omnimarket.models.lane_work_worker_brief.model_worker_brief_write import (
    ModelWorkerBriefWriteRequest,
)
from omnimarket.nodes.node_lane_work_worker_brief_write_effect.handlers.handler_lane_work_worker_brief_write import (
    HandlerLaneWorkWorkerBriefWrite,
)


def main() -> int:
    try:
        request = ModelWorkerBriefWriteRequest.model_validate_json(sys.stdin.read())
        result = HandlerLaneWorkWorkerBriefWrite().handle(request)
    except (ValidationError, ValueError) as exc:
        sys.stderr.write(f"brief not written: {exc}\n")
        return 2
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
