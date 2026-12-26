# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The journal the adapter writes its own records to (OMN-22016, OMN-27492)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.claude_code_binding import ModelAdditiveMissRecord


class ProtocolAdditiveMissJournal(Protocol):
    """Journal one record; its correlation id joins it to the hook's invocation."""

    def journal(self, record: ModelAdditiveMissRecord, correlation_id: str) -> None: ...

    def journal_restore(
        self, session_id: str, compaction_id: str, injected_text: str | None
    ) -> None:
        """Queue the restore measure command; ``None`` text means no block was injected."""
        ...
