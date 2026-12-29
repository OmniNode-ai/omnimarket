# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A hosted save of a key that names a server of the customer's own (OMN-28737)."""

from __future__ import annotations

from typing import NoReturn, Protocol, runtime_checkable


@runtime_checkable
class ProtocolHostedServerSave(Protocol):
    """Refuses such a save; the text says which of two reasons."""

    async def handle(self, provider: str, base_url: str) -> NoReturn: ...


__all__ = ["ProtocolHostedServerSave"]
