# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One host's side of the unit sweep (OMN-28581), run on that host by the sweeping host.

``read`` compares each registry unit on this host and prints one JSON line. ``install <unit>``
installs one stale or missing unit through the registry units installer, refused unless the contract lets
that unit be restarted by itself.
"""

from __future__ import annotations

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    for_host_platform,
    host_platform,
)

from .handlers import handler_host_reconcile_effect as host_units


def main(argv: list[str] | None = None) -> int:
    return host_units.host_verb(
        argv, HandlerRegistryUnits().handle, for_host_platform, host_platform()
    )


if __name__ == "__main__":
    raise SystemExit(main())
