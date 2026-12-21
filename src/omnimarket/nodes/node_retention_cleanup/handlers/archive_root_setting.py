# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The archive root of a lab host, read from the settings store before the environment (OMN-28081).

``archive_roots.{host}`` of the ``node_retention_cleanup`` overlay names the folder a host's archive entries copy into.
This host's snapshot of the store answers first; a host the store holds no row for keeps the value of the contract's
``archive_root_env``, so no host changes until a row is set for it.
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.handlers.overlay_store.snapshot_document import read_snapshot_overlay
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionPolicy,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_cleanup_overlay import (
    ModelRetentionCleanupOverlay,
)

OVERLAY_ID = "node_retention_cleanup"


def stored_archive_root(
    host: str, policy: FileRetentionPolicy, home: Path | None = None
) -> str:
    """The archive root the store holds for ``host``, or empty when it holds no row for it."""
    if not host:
        return ""
    overlay = read_snapshot_overlay(
        OVERLAY_ID, ModelRetentionCleanupOverlay, policy.store_snapshot_relpath, home
    )
    return "" if overlay is None else overlay.archive_roots.get(host, "")
