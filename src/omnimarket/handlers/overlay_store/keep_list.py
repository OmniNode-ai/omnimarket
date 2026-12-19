# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The keep-list of a host's overlay store reader: its overlay file's list plus the one the store holds (OMN-20804).

RULING 2026-12-10T12:18:31Z: an overlay file carries a bootstrap pointer, an operational setting is a store write. Which overlay documents a host
keeps a snapshot of is operational, so the store holds it under ``KEEP_LIST_OVERLAY_ID`` and a refresh reads that record first, keeps
what it names beside what the file names, and writes the record to the same snapshot root as any kept overlay. A consumer's read
touches no broker, so it takes the list from that snapshot: :func:`kept_policies` is the one place both paths merge them. A store
record that is absent or does not validate leaves the file's list as it stands.
"""

from __future__ import annotations

from collections.abc import Mapping

import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.snapshot_root import (
    FileOverlaySnapshot,
    OverlaySnapshotError,
)
from omnimarket.models.overlay_store import (
    ModelOverlayReadPolicy,
    ModelOverlayStoreKeepList,
)

KEEP_LIST_OVERLAY_ID = "overlay_store_keep_list"
# The record is kept like the overlay no loader asserts: a stale copy is still read, the host never stops for the store.
KEEP_LIST_POLICY = ModelOverlayReadPolicy(stale_after_s=21600, on_stale="read")


def kept_policies(
    file_policies: Mapping[str, ModelOverlayReadPolicy], snapshot: FileOverlaySnapshot
) -> dict[str, ModelOverlayReadPolicy]:
    """The file's list, the keep-list record this host last wrote, and the record itself, which is always kept.

    A name both name takes the store's policy, so a bound is changed by a store write alone."""
    merged = dict(file_policies)
    try:
        snapshot.read_stamp(KEEP_LIST_OVERLAY_ID)
        stored = ModelOverlayStoreKeepList.model_validate(
            snapshot.read_document(KEEP_LIST_OVERLAY_ID)
        )
    except (OverlaySnapshotError, ValidationError, OSError, yaml.YAMLError):
        stored = ModelOverlayStoreKeepList()
    merged.update(stored.kept)
    merged[KEEP_LIST_OVERLAY_ID] = KEEP_LIST_POLICY
    return merged


def stored_keep_ids(snapshot: FileOverlaySnapshot) -> tuple[str, ...]:
    """The overlay ids the keep-list snapshot on this host names, with the record's own id: what a host must hold to resume its listen."""
    return tuple(kept_policies({}, snapshot))


__all__ = [
    "KEEP_LIST_OVERLAY_ID",
    "KEEP_LIST_POLICY",
    "kept_policies",
    "stored_keep_ids",
]
