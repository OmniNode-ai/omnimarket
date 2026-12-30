# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The record of the newest proven build, one JSON file a second namespace's update reads (OMN-28156)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_proven_build import (
    ModelProvenBuild,
)


class FileProvenBuild:
    """The proven build as one JSON file; a missing, unreadable or malformed file records none."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelProvenBuild | None:
        try:
            return ModelProvenBuild.model_validate_json(
                self._path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None

    def write(self, build: ModelProvenBuild) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staged = self._path.with_name(self._path.name + ".tmp")
        staged.write_text(build.model_dump_json(), encoding="utf-8")
        staged.replace(self._path)


__all__: list[str] = ["FileProvenBuild"]
