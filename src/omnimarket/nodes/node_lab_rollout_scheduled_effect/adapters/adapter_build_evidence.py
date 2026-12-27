# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Atomic evidence for an image push independent of deployment state."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_lab_build import (
    ModelLabBuildReceipt,
)


class BuildEvidence:
    """All operations are serialized by the existing rollout lock."""

    def __init__(self, directory: Path, request_id: UUID) -> None:
        self.path = directory / f"{request_id}.json"

    def load(self) -> ModelLabBuildReceipt | None:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return None
        return ModelLabBuildReceipt.model_validate_json(raw)

    def save(self, record: ModelLabBuildReceipt) -> None:
        directory = self.path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, delete=False) as staging:
            staging.write(record.model_dump_json().encode())
            staging.flush()
            os.fsync(staging.fileno())
        os.replace(staging.name, self.path)
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
