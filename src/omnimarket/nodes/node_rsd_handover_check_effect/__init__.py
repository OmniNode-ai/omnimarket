# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check: the repository's own checks at the pushed commit (OMN-28204)."""

from typing import TYPE_CHECKING

# Loaded on first use: the contract reader is run as a command of this package once per
# check, and loading the hand-over handler for it spends the check's own time limit.
if TYPE_CHECKING:
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_first_look_record import (
        HandlerRsdFirstLookRecord as HandlerRsdFirstLookRecord,
    )
    from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
        HandlerRsdHandoverCheck,
    )
    from omnimarket.nodes.node_rsd_handover_check_effect.node import (
        NodeRsdHandoverCheckEffect,
    )

__all__ = ["HandlerRsdHandoverCheck", "NodeRsdHandoverCheckEffect"]


def __getattr__(name: str) -> object:
    if name == "HandlerRsdHandoverCheck":
        from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
            HandlerRsdHandoverCheck,
        )

        return HandlerRsdHandoverCheck
    if name == "NodeRsdHandoverCheckEffect":
        from omnimarket.nodes.node_rsd_handover_check_effect.node import (
            NodeRsdHandoverCheckEffect,
        )

        return NodeRsdHandoverCheckEffect
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
