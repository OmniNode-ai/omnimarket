# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What storing queue lines asks of the queue."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol


class ProtocolQueueStore(Protocol):
    """The lane queue's rows and documents."""

    def rows(self) -> dict[str, dict[str, Any]]: ...

    def row(self, item: str) -> dict[str, Any] | None: ...

    def document(self, item: str) -> str | None: ...

    def documents(self) -> dict[str, str]: ...

    def put_document(self, item: str, text: str) -> None: ...

    def enqueue_documents(
        self,
        documents: Mapping[str, str],
        *,
        held: bool = False,
        hold_reason: str = "",
        held_until: datetime | None = None,
    ) -> int: ...

    def retire(self, item: str, placer: str, reason: str) -> bool: ...
