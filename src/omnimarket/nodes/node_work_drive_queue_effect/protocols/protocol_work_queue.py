# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The part of the fill's queue door this node uses."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class ProtocolWorkQueue(Protocol):
    def rows(self) -> dict[str, dict[str, Any]]: ...

    def documents(self) -> dict[str, str]: ...

    def enqueue_documents(self, documents: Mapping[str, str]) -> int: ...
