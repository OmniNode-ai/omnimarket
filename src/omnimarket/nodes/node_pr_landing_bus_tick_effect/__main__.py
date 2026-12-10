# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""python -m omnimarket.nodes.node_pr_landing_bus_tick_effect: one pass, or one request (OMN-19998)."""

from __future__ import annotations

import sys

from omnimarket.nodes.node_pr_landing_bus_tick_effect.runtime_bus_tick import main

raise SystemExit(main(sys.argv[1:]))
