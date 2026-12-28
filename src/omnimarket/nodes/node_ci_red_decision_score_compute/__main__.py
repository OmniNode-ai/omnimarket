# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Read one score request on stdin, write the report JSON on stdout."""

from __future__ import annotations

import sys

from omnimarket.nodes.node_ci_red_decision_score_compute.handlers.handler_ci_red_decision_score import (
    HandlerCiRedDecisionScore,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_request import (
    ModelCiRedDecisionScoreRequest,
)


def main() -> int:
    request = ModelCiRedDecisionScoreRequest.model_validate_json(sys.stdin.read())
    handler = HandlerCiRedDecisionScore()
    report = handler.handle(request)
    sys.stdout.write(report.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
