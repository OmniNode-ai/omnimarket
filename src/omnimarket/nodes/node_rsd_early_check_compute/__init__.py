# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Before-start check of a job from its own start papers (OMN-28584)."""

from typing import TYPE_CHECKING

from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_early_check import (
    HandlerRsdEarlyCheck,
)

# Named for type readers only: each module is also run as a command of its own.
if TYPE_CHECKING:
    from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_first_look import (
        HandlerRsdFirstLook as HandlerRsdFirstLook,
    )

__all__ = ["HandlerRsdEarlyCheck"]
