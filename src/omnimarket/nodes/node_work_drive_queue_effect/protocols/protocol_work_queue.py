# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The part of the fill's queue door this node uses."""

from __future__ import annotations

from typing import Any, Protocol


class ProtocolWorkQueue(Protocol):
    def rows(self) -> dict[str, dict[str, Any]]: ...

    def documents(self) -> dict[str, str]: ...

    def row(self, item: str) -> dict[str, Any] | None: ...

    def lease(self, item: str, placer: str) -> bool: ...

    def complete(self, item: str, placer: str, reason: str = "") -> bool: ...
