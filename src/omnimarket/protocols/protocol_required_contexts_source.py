# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rows of the required-contexts projection, as a reader takes them (OMN-26316)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_required_contexts_row import ModelRequiredContextsRow


class ProtocolRequiredContextsSource(Protocol):
    def read_rows(self) -> tuple[ModelRequiredContextsRow, ...]: ...


__all__ = ["ProtocolRequiredContextsSource"]
