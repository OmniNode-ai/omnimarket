# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports the lane refresh handler is built on."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_shared_lane_refresh_effect.models.model_lab_lane_refresh import (
    ModelLabLaneDeployment,
)


class ProtocolLabLaneRunner(Protocol):
    def run(self, argv: list[str]) -> int: ...


class ProtocolLabLaneReader(Protocol):
    """Reads the live Deployments of the shared lane, never a receipt."""

    def read_deployments(self) -> list[ModelLabLaneDeployment]: ...
