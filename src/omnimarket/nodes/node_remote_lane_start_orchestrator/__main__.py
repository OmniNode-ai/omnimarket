# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Entry point of the lane leader: run one lane start and stay alive for the lane's life.

Run it through the node runner, or directly:

    onex run-node node_remote_lane_start_orchestrator -- < request.json
    python -m omnimarket.nodes.node_remote_lane_start_orchestrator < request.json

The request is one ModelRemoteLaneStartRunRequest as JSON on stdin. The deployment facts are
the ``remote_lane_start`` overlay (``ONEX_SKILL_OVERLAY_ROOTS``); a key no overlay supplies
refuses naming it. A SIGTERM stops the engine and closes the lane only when the stop is confirmed.
The printed REMOTE-LANE lines, RECEIPT and OK/FAILED line go to stdout; the exit code is the
overlay's ``exit_codes`` entry for the status, diagnostic only: the ledger decides what happened.
"""

from __future__ import annotations

import signal
import sys
from types import FrameType

from omnimarket.nodes.node_remote_lane_start_orchestrator.container.container_lane_start import (
    build_leader,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    ModelRemoteLaneStartRunRequest,
)


def main() -> int:
    request = ModelRemoteLaneStartRunRequest.model_validate_json(sys.stdin.read())
    leader = build_leader()

    def on_sigterm(_signum: int, _frame: FrameType | None) -> None:
        leader.request_stop()

    signal.signal(signal.SIGTERM, on_sigterm)
    result = leader.handle(request)
    for line in result.lines:
        sys.stdout.write(line + "\n")
    sys.stdout.flush()
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
