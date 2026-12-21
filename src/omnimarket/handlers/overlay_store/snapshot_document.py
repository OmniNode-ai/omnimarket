# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One overlay document from this host's snapshot of the settings store (OMN-28081).

The overlay store reader keeps a snapshot of each kept overlay under the user's home (a file and a stamp holding the file's
digest). A setting a node reads per host (a host's archive root, a host's watched volumes) is read from that snapshot first:
the file is shown to be what its stamp describes before it is parsed, and a snapshot that is present but unusable refuses
and never reads as absent. ``None`` means the host holds no snapshot of the overlay, and the caller then falls to its own
bootstrap source.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from omnimarket.handlers.overlay_store.snapshot_root import (
    FileOverlaySnapshot,
    OverlaySnapshotError,
)


class StoreSnapshotUnusableError(RuntimeError):
    """The host's snapshot of an overlay is present and cannot be used."""


def read_snapshot_overlay[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    home_relpath: str,
    home: Path | None = None,
) -> ModelT | None:
    """The overlay ``overlay_id`` the snapshot under ``<home>/<home_relpath>`` holds, validated by ``model``, else ``None``."""
    if not home_relpath:
        return None
    snapshot = FileOverlaySnapshot(
        (Path.home() if home is None else home) / home_relpath
    )
    if not snapshot.path_of(overlay_id).is_file():
        return None
    try:
        snapshot.read_stamp(overlay_id)
        return model.model_validate(snapshot.read_document(overlay_id))
    except (OverlaySnapshotError, ValidationError, OSError, yaml.YAMLError) as exc:
        raise StoreSnapshotUnusableError(
            f"{overlay_id}: the host's store snapshot is unusable ({type(exc).__name__})"
        ) from None


__all__ = ["StoreSnapshotUnusableError", "read_snapshot_overlay"]
