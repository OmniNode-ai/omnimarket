# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab broker's hook event intake protocol."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.hook_source.model_hook_source import ModelSourceRead


class ProtocolHookSource(Protocol):
    """Reads the lab broker's hook event topic from the given offsets (``None``: from ``start_ms``)."""

    def read(
        self,
        topic: str,
        positions: dict[int, int] | None,
        start_ms: int,
        max_records: int,
    ) -> ModelSourceRead:
        """Read up to max_records from the topic at the saved positions or from start_ms."""


__all__ = ["ProtocolHookSource"]
