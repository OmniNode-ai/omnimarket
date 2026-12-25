# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the review gateway asks whether a catalogued key has a value (OMN-24239).

The gateway skips a catalogued key whose value is missing, and it asked only the host's own
credential table. A machine whose overlay declares a secret store keeps every key in that store
and reads it by reference (OMN-21148), so on such a machine the table never holds the value and
every catalogued key looked missing: the gateway answered 503 for want of a key the store had.
The gateway now asks the machine's declared store there, and keeps the host's table only on a
machine that declares none. The value is still resolved by the delegation call at its own boundary.
"""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_secret_store_effect.handlers.delegation_key_store import (
    NodeSecretStore,
    machine_store_declared,
)


class ProtocolGatewayKeyValues(Protocol):
    """The one read the gateway makes of a key's value."""

    async def get_secret(self, key: str) -> str | None: ...


def gateway_key_values(
    host_table: ProtocolGatewayKeyValues,
) -> ProtocolGatewayKeyValues:
    """The declared store on a machine that has one, else the host's own credential table."""
    if machine_store_declared():
        return NodeSecretStore()
    return host_table


__all__ = ["ProtocolGatewayKeyValues", "gateway_key_values"]
