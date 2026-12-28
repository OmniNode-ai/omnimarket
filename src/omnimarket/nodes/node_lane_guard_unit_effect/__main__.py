# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one size check over the host's guarded lanes (python -m ...), the call of the host timer."""

import sys

from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_lane_disk_budget import (
    run,
)

if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:], process_environment()))
