# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``cat FOLDER/*.json | python -m omnimarket.nodes.node_rsd_early_check_compute`` (one row per line).

With the argument ``local``, ``answers`` or ``score`` it reads one JSON request on standard input instead.
"""

import sys

from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_early_summary import (
    HandlerRsdEarlySummary,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_local_check import (
    HandlerRsdLocalCheck,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_observe_rows import (
    HandlerRsdObserveRows,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_score_answers import (
    HandlerRsdScoreAnswers,
)
from omnimarket.nodes.node_rsd_early_check_compute.runtime_rsd_early_check import main
from omnimarket.nodes.node_rsd_early_check_compute.runtime_rsd_observed import run

if __name__ == "__main__":
    if sys.argv[1:] in (["local"], ["answers"], ["score"]):
        raise SystemExit(
            run(
                sys.argv[1],
                sys.stdin.read(),
                HandlerRsdLocalCheck(),
                HandlerRsdObserveRows(),
                HandlerRsdScoreAnswers(),
            )
        )
    raise SystemExit(main(sys.stdin, HandlerRsdEarlySummary()))
