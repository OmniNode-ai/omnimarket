# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_pr_landing_heal_effect.runtime_pr_landing_heal_pass heal-step|heal-run``: the
entry point of the heal's step of the landing pass (OMN-27684). The step is in handlers/handler_pr_landing_heal.py."""

from __future__ import annotations

from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HandlerPrLandingHealPass as HandlerPrLandingHealPass,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HandlerPrLandingHealTargets as HandlerPrLandingHealTargets,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    heal_pass_main,
)

if __name__ == "__main__":
    raise SystemExit(heal_pass_main())
