# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a node needs of node_docker_engine_effect: one engine call per request (OMN-28167)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.docker_engine import (
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)


class ProtocolDockerEngine(Protocol):
    """One Docker engine call."""

    def handle(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult: ...
