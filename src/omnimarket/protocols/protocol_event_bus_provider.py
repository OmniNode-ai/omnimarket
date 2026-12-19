# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port through which a publisher receives its event bus instead of building one."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnibase_infra.protocols import ProtocolEventBusLike


class BusNotConfiguredError(RuntimeError):
    """The provider has no broker address to connect to."""


@runtime_checkable
class ProtocolEventBusProvider(Protocol):
    """Supplies a started shared bus and closes it; the owner of the wiring injects it."""

    async def get_bus(self) -> ProtocolEventBusLike:
        """The shared bus; raises ``BusNotConfiguredError`` when no broker is configured."""
        ...

    async def close(self) -> None:
        """Release the bus if one was started."""
        ...


__all__: list[str] = ["BusNotConfiguredError", "ProtocolEventBusProvider"]
