# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ProtocolLaneHostPool that reads the pool snapshot the placement reader publishes as a JSON file."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from omnibase_spi.contracts.services import (
    ModelLaneHostPoolRequest,
    ModelLaneHostPoolSnapshot,
)


class PoolSnapshotFile:
    """Implements ProtocolLaneHostPool from ``remote_lane_start.pool_snapshot_path``."""

    synchronous_execution: ClassVar[bool] = True

    def __init__(self, path: Path) -> None:
        self._path = path

    def read_pool(self, request: ModelLaneHostPoolRequest) -> ModelLaneHostPoolSnapshot:
        return ModelLaneHostPoolSnapshot.model_validate_json(
            self._path.read_text(encoding="utf-8")
        )
