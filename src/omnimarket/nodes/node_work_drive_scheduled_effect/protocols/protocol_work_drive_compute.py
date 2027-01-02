# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who answers one change."""

from typing import Protocol

from omnimarket.models.work_drive.model_work_drive_compute import (
    ModelWorkDriveComputeRequest,
    ModelWorkDriveComputeResult,
)


class ProtocolWorkDriveCompute(Protocol):
    def handle(
        self, request: ModelWorkDriveComputeRequest
    ) -> ModelWorkDriveComputeResult:
        """The state and next step of one change."""
        ...
