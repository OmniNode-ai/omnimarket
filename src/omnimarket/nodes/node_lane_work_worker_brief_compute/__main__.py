# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lane_work_worker_brief_compute``: build one worker brief from stdin.

Reads one ``ModelWorkerBriefRequest`` as JSON on stdin and prints the
``ModelWorkerBriefResult`` as JSON on stdout. Exit 0 on a brief, 2 when the
request does not parse.
"""

from __future__ import annotations

import sys

from pydantic import ValidationError

from omnimarket.nodes.node_lane_work_worker_brief_compute.handlers.handler_lane_work_worker_brief import (
    HandlerLaneWorkWorkerBrief,
)
from omnimarket.nodes.node_lane_work_worker_brief_compute.models.model_worker_brief_request import (
    ModelWorkerBriefRequest,
)


def main() -> int:
    try:
        request = ModelWorkerBriefRequest.model_validate_json(sys.stdin.read())
    except ValidationError as exc:
        sys.stderr.write(f"request does not parse: {exc}\n")
        return 2
    result = HandlerLaneWorkWorkerBrief().handle(request)
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
