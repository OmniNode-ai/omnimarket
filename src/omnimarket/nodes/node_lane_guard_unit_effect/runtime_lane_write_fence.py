# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The program a host's lane environment names in ``ONEX_LANE_WRITE_FENCE`` (OMN-28167).

The guard program puts it before the lane's command:
``python -m omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_write_fence -- <command>``.
"""

from __future__ import annotations

import sys

from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_write_fence import (
    HandlerWriteFence,
    run,
)

if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:], process_environment(), HandlerWriteFence))
