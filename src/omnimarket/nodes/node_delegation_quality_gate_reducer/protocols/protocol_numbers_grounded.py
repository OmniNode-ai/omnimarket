# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuses a number that neither the request nor a file that was read holds."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_identifier_grounding import (
    ModelUngroundedIdentifier,
)


@runtime_checkable
class ProtocolNumbersGrounded(Protocol):
    """Refuses a number that neither the request nor a file that was read holds."""

    def handle(
        self,
        content: str,
        grounding_source: str | None,
        *,
        files_read: tuple[str, ...] = (),
    ) -> tuple[str | None, bool, tuple[ModelUngroundedIdentifier, ...]]: ...
