# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the host disk executor asks before it removes a folder (OMN-28167)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
        ModelJobReadingSettings,
    )


class ProtocolHeldPaths(Protocol):
    """What live processes hold: their folders and the texts they name paths in."""

    @property
    def directories(self) -> list[Path]: ...

    @property
    def blobs(self) -> list[str]: ...


class ProtocolHostDiskFolderChecks(Protocol):
    def job_of(self, name: str, job_name_patterns: tuple[str, ...]) -> str: ...

    def jobs(
        self, folder_names: tuple[str, ...], settings: ModelJobReadingSettings
    ) -> tuple[tuple[str, ...], tuple[str, ...]] | None: ...

    def own_work(
        self, folder: Path, settings: ModelJobReadingSettings
    ) -> bool | None: ...

    def records_due(
        self, folder_names: tuple[str, ...], settings: ModelJobReadingSettings
    ) -> frozenset[str]: ...

    def record_files(
        self, folder: Path, settings: ModelJobReadingSettings
    ) -> tuple[Path, ...] | None: ...

    def process_references(self) -> ProtocolHeldPaths | None: ...
