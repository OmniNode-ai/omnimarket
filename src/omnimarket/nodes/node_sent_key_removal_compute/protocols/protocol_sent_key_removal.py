# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cuts the keys a call was made with out of what the server answered.
It also refuses a key with a character that no API key can have.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProtocolSentKeyRemoval(Protocol):
    """Cuts sent keys out of an answer, and refuses a key that cannot be one."""

    def cut(self, value: Any, secrets: tuple[str, ...]) -> Any: ...

    def refuse_unusable(self, key: str, error: type[Exception]) -> None:
        """Raise ``error``, without the key, for a sign that no API key can have."""
        ...

    def require_sendable(self, key: str, secret_ref: str | None) -> None:
        """Raise ``ValueError``, without the key, for such a key that is saved."""
        ...
