# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_onex_install_canary_effect: the public install line, run for real in an empty customer home (OMN-25070).

The handler is loaded on first use, not on import: the nightly runner starts ``python3 -m`` on this package with only
the standard library available, and the handler's models need pydantic.
"""

from __future__ import annotations

_LOADED_ON_FIRST_USE = ("HandlerOnexInstallCanary", "NodeOnexInstallCanaryEffect")


def __getattr__(name: str) -> object:
    if name not in _LOADED_ON_FIRST_USE:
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
