# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Event bus surface shared by the delegation dispatch ports."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable


class ProtocolDelegationEventBus(Protocol):
    """Event bus surface required by the runtime delegation dispatch port."""

    async def publish(
        self,
        topic: str,
        key: bytes | None,
        value: bytes,
        headers: object = None,
    ) -> None: ...

    async def subscribe(
        self,
        topic: str,
        node_identity: object | None = None,
        on_message: Callable[[object], Awaitable[None]] | None = None,
        **kwargs: object,
    ) -> Callable[[], Awaitable[None]]: ...


@runtime_checkable
class ProtocolDelegationUngroupedBus(Protocol):
    """A bus that reads a topic from its log end with no consumer group (OMN-21996).

    ``subscribe_ungrouped`` returns once every partition has a position, so a
    record published right after it returns is delivered, and nothing is left on
    the broker when the returned callable stops the read.
    """

    async def subscribe_ungrouped(
        self,
        topic: str,
        on_message: Callable[[object], Awaitable[None]],
    ) -> Callable[[], Awaitable[None]]: ...


__all__ = ["ProtocolDelegationEventBus", "ProtocolDelegationUngroupedBus"]
