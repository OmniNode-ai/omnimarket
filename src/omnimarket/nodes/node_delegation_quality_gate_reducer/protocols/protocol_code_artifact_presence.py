# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads whether an answer contains a code artifact."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_code_artifact_presence import (
    ModelCodeArtifactPresence,
    ModelCodeArtifactPresenceRequest,
)


@runtime_checkable
class ProtocolCodeArtifactPresence(Protocol):
    """Reads whether an answer contains a code artifact."""

    def handle(
        self, request: ModelCodeArtifactPresenceRequest
    ) -> ModelCodeArtifactPresence: ...
