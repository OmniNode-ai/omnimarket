# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tells which folder a delegated model may read."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.open_project import (
    ModelOpenProjectRequest,
    ModelOpenProjectResult,
)


@runtime_checkable
class ProtocolOpenProject(Protocol):
    """Tells which folder a delegated model may read."""

    def handle(self, request: ModelOpenProjectRequest) -> ModelOpenProjectResult: ...
