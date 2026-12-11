# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_onex_install_canary_effect: the public install line, run for real in an empty customer home (OMN-25070).

The handler is loaded on first use, not on import: the nightly runner starts ``python3 -m`` on this package with only
the standard library available, and the handler's models need pydantic.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from omnimarket.nodes.node_onex_install_canary_effect.handlers.handler_onex_install_canary import (
        HandlerOnexInstallCanary,
    )

__all__ = ["HandlerOnexInstallCanary", "NodeOnexInstallCanaryEffect"]


def __getattr__(name: str) -> object:
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from omnimarket.nodes.node_onex_install_canary_effect.handlers.handler_onex_install_canary import (
        HandlerOnexInstallCanary,
    )

    class NodeOnexInstallCanaryEffect(HandlerOnexInstallCanary):
        """ONEX entry-point wrapper for HandlerOnexInstallCanary."""

    globals().update(
        HandlerOnexInstallCanary=HandlerOnexInstallCanary,
        NodeOnexInstallCanaryEffect=NodeOnexInstallCanaryEffect,
    )
    return globals()[name]
