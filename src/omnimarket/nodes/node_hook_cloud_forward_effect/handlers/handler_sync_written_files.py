# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put the files a caller wrote, and the folders that name them, on disk (OMN-28013).

Each file and folder is flushed by its own ``fsync``, so the cost and the wait are those of the caller's own
writes and not of everything else the host has waiting to be written. The files go first, several at a time so
the file system can commit them together, then the folders in the order given. A path that is no longer there
is passed over: the caller moved or removed it, and the folder's flush records that. Any other failure is
raised, so a caller never records progress over a write that did not reach the disk.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from omnimarket.nodes.node_hook_cloud_forward_effect.models.model_sync_written_files import (
    ModelSyncWrittenFiles,
    ModelSyncWrittenFilesResult,
)


def _fsync_path(path: Path) -> bool:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return True


class HandlerSyncWrittenFiles:
    """``fsync`` every file of a request, then every folder of it."""

    @staticmethod
    def handle(request: ModelSyncWrittenFiles) -> ModelSyncWrittenFilesResult:
        with ThreadPoolExecutor() as pool:
            files = sum(pool.map(_fsync_path, request.files))
        folders = sum(_fsync_path(folder) for folder in request.folders)
        return ModelSyncWrittenFilesResult(files=files, folders=folders)


__all__ = ["HandlerSyncWrittenFiles"]
