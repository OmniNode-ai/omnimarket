# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One overlay document from this host's snapshot of the settings store (OMN-28081).

The overlay store reader keeps a snapshot of each kept overlay under a folder the reading node's contract declares (a file and
a stamp holding the file's digest). A setting a node reads per host (a host's archive root, a host's watched volumes) is read from that snapshot first:
the file is shown to be what its stamp describes before it is parsed, and a snapshot that is present but unusable refuses
and never reads as absent. ``None`` means the host holds no snapshot of the overlay, and the caller then falls to its own
bootstrap source.

:func:`read_fresh_snapshot_overlay` also judges how long ago the copy was last refreshed, against the bound the host's keep
list gives that overlay (OMN-28320).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from omnimarket.handlers.overlay_store.keep_list import kept_policies
from omnimarket.handlers.overlay_store.snapshot_root import (
    FileOverlaySnapshot,
    OverlaySnapshotError,
)
from omnimarket.models.overlay_store import ModelOverlaySnapshotStamp


class StoreSnapshotUnusableError(RuntimeError):
    """The host's snapshot of an overlay is present and cannot be used."""


def _read_copy[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    snapshot_root: str,
) -> tuple[FileOverlaySnapshot, ModelOverlaySnapshotStamp, ModelT] | None:
    """The held copy with its stamp, once the file is shown to match it; ``None`` when the host holds none."""
    if not snapshot_root:
        return None
    snapshot = FileOverlaySnapshot(Path(snapshot_root).expanduser())
    if not snapshot.path_of(overlay_id).is_file():
        return None
    try:
        stamp = snapshot.read_stamp(overlay_id)
        document = model.model_validate(snapshot.read_document(overlay_id))
    except (OverlaySnapshotError, ValidationError, OSError, yaml.YAMLError) as exc:
        raise StoreSnapshotUnusableError(
            f"{overlay_id}: the host's store snapshot is unusable ({type(exc).__name__})"
        ) from None
    return snapshot, stamp, document


def read_snapshot_overlay[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    snapshot_root: str,
) -> ModelT | None:
    """The overlay ``overlay_id`` the snapshot under ``snapshot_root`` holds, validated by ``model``, else ``None``."""
    held = _read_copy(overlay_id, model, snapshot_root)
    return None if held is None else held[2]


def read_fresh_snapshot_overlay[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    snapshot_root: str,
    *,
    now: datetime,
) -> ModelT | None:
    """As :func:`read_snapshot_overlay`, but only a copy refreshed within its keep-list bound is returned.

    The age is that of ``written_at``, which every refresh renews; ``loaded_at`` is the last set in the store and grows old
    for a setting nothing asserts again. A copy the host's keep list does not bound, or one older than the bound, raises
    :class:`StoreSnapshotUnusableError`. ``None`` still means the host holds no copy.
    """
    held = _read_copy(overlay_id, model, snapshot_root)
    if held is None:
        return None
    snapshot, stamp, document = held
    policy = kept_policies({}, snapshot).get(overlay_id)
    if policy is None:
        raise StoreSnapshotUnusableError(
            f"{overlay_id}: the host's keep list gives its store snapshot no bound"
        )
    if now - stamp.written_at > timedelta(seconds=policy.stale_after_s):
        raise StoreSnapshotUnusableError(
            f"{overlay_id}: the host's store snapshot was last refreshed longer ago than its bound"
        )
    return document


__all__ = [
    "StoreSnapshotUnusableError",
    "read_fresh_snapshot_overlay",
    "read_snapshot_overlay",
]
