# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket's holds with the running workloads' verdict first, and the handlers the closer is given for them (OMN-26906)."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_proof import (
    ModelRunningReading,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_running_build import (
    ModelRunningBuildDecisionRequest,
    ModelRunningBuildObservation,
    ModelRunningBuildReadRequest,
    ModelRunningBuildVerdict,
)


class ModelRunningBuildHoldsRequest(BaseModel):
    """A ticket's newest merge per repository, and what the running build read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    home: Path
    merges: dict[str, tuple[str, str]]
    overlay: ModelCloseoutScopeOverlay
    reading: ModelRunningReading


class ModelRunningBuildHolds(BaseModel):
    """One line per reason a merge is not proven running."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    holds: tuple[str, ...] = ()


class ProtocolRunningBuildRead(Protocol):
    """Reads what every expected workload serves."""

    def handle(
        self, request: ModelRunningBuildReadRequest
    ) -> ModelRunningBuildObservation: ...


class ProtocolRunningBuildDecision(Protocol):
    """Answers whether a merge runs, from the observation and the containment answers."""

    def handle(
        self, request: ModelRunningBuildDecisionRequest
    ) -> ModelRunningBuildVerdict: ...


__all__ = [
    "ModelRunningBuildHolds",
    "ModelRunningBuildHoldsRequest",
    "ProtocolRunningBuildDecision",
    "ProtocolRunningBuildRead",
]
