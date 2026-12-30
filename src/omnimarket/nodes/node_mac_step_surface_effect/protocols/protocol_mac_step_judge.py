# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open-step reader the surface node resolves from its container (OMN-27737)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.mac_step.model_mac_step import (
    ModelMacStepRequest,
    ModelMacStepResult,
)


class ProtocolMacStepJudge(Protocol):
    """Judges which Mac steps in given ledger rows are open; HandlerMacStep is the implementation."""

    def handle(self, request: ModelMacStepRequest) -> ModelMacStepResult: ...
