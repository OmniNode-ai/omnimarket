# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The run pass the surface node resolves from its container for ``run_open`` (OMN-27861)."""

from __future__ import annotations

from typing import Protocol

from ..models.model_mac_step_surface import (
    ModelMacStepSurfaceRequest,
    ModelMacStepSurfaceResult,
)


class ProtocolMacStepRunHandler(Protocol):
    """Runs the open declared steps in the request's ledger rows; HandlerMacStepRun is the implementation."""

    def handle(
        self, request: ModelMacStepSurfaceRequest
    ) -> ModelMacStepSurfaceResult: ...
