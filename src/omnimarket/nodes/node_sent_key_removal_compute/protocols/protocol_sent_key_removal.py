# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cuts the keys a call was made with out of what the server answered."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProtocolSentKeyRemoval(Protocol):
    """Cuts the keys a call was made with out of what the server answered."""

    def cut(self, value: Any, secrets: tuple[str, ...]) -> Any: ...
