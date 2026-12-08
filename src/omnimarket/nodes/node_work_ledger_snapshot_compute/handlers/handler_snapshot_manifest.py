# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_work_ledger_snapshot_compute (OMN-19609, L14).

Ordering contract: imported history (null ledger_seq) by legacy_ordinal, then sequenced
rows by ledger_seq. Rows above snapshot_seq are outside the snapshot.
"""

from __future__ import annotations

import hashlib

from omnimarket.nodes.node_work_ledger_snapshot_compute.models.model_snapshot_manifest import (
    ModelSnapshotManifest,
    ModelSnapshotRequest,
    ModelSnapshotRow,
)


def _order_key(row: ModelSnapshotRow) -> tuple[int, int, str]:
    if row.ledger_seq is None:
        return (
            0,
            row.legacy_ordinal if row.legacy_ordinal is not None else 0,
            row.row_id,
        )
    return (1, row.ledger_seq, row.row_id)


class HandlerSnapshotManifest:
    """Names and hashes the rows at or before snapshot_seq."""

    def handle(self, request: ModelSnapshotRequest) -> ModelSnapshotManifest:
        inside = [
            r
            for r in request.rows
            if r.ledger_seq is None or r.ledger_seq <= request.snapshot_seq
        ]
        ordered = sorted(inside, key=_order_key)
        digest = hashlib.sha256()
        for row in ordered:
            digest.update(row.row_id.encode("utf-8"))
            digest.update(b"\x00")
            digest.update(row.raw_row.encode("utf-8"))
            digest.update(b"\x00")
        ordered_hash = digest.hexdigest()
        return ModelSnapshotManifest(
            snapshot_seq=request.snapshot_seq,
            row_count=len(ordered),
            ordered_row_ids=[r.row_id for r in ordered],
            ordered_hash=ordered_hash,
            matches_live=(
                None if request.live_hash is None else request.live_hash == ordered_hash
            ),
        )
