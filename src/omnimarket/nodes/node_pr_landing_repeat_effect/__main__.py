# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_pr_landing_repeat_effect --state-dir <dir>``."""

import sys

from omnimarket.nodes.node_pr_landing_repeat_effect.handlers.handler_landing_repeat import (
    HandlerLandingRepeat,
)

raise SystemExit(HandlerLandingRepeat.main(sys.argv[1:]))
