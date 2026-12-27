# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``cat FOLDER/*.json | python -m omnimarket.nodes.node_rsd_early_check_compute`` (one row per line)."""

import sys

from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_early_summary import (
    HandlerRsdEarlySummary,
)
from omnimarket.nodes.node_rsd_early_check_compute.runtime_rsd_early_check import main

if __name__ == "__main__":
    raise SystemExit(main(sys.stdin, HandlerRsdEarlySummary()))
