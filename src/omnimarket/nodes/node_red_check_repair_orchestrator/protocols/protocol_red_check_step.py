# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one port the orchestrator sends its steps to."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.red_check_repair.model_red_check_observation import (
    ModelRedCheckObservation,
)
from omnimarket.models.red_check_repair.model_red_check_step_command import (
    ModelRedCheckStepCommand,
)


@runtime_checkable
class ProtocolRedCheckStep(Protocol):
    """Execute one step and say what it saw."""

    def handle(self, request: ModelRedCheckStepCommand) -> ModelRedCheckObservation: ...
