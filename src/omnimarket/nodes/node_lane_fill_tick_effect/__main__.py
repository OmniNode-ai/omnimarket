# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one lab fill-tick pass: ``python -m omnimarket.nodes.node_lane_fill_tick_effect``."""

from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import main

if __name__ == "__main__":
    raise SystemExit(main())
