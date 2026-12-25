# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-ledger snapshot manifest names the rows at or before snapshot_seq in the
ordering contract and hashes them, so a restore drill can compare hashes (OMN-19609, L14)."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_snapshot_compute.handlers.handler_snapshot_manifest import (
    HandlerSnapshotManifest,
)
from omnimarket.nodes.node_work_ledger_snapshot_compute.models.model_snapshot_manifest import (
    ModelSnapshotRequest,
    ModelSnapshotRow,
)

pytestmark = pytest.mark.unit

NODE = "node_work_ledger_snapshot_compute"
REPO = Path(__file__).resolve().parents[3]


def _rows() -> list[ModelSnapshotRow]:
    return [
        ModelSnapshotRow(
            row_id="c", ledger_seq=2, legacy_ordinal=None, raw_row="row c"
        ),
        ModelSnapshotRow(
            row_id="a", ledger_seq=None, legacy_ordinal=1, raw_row="row a"
        ),
        ModelSnapshotRow(
            row_id="b", ledger_seq=None, legacy_ordinal=2, raw_row="row b"
        ),
        ModelSnapshotRow(
            row_id="d", ledger_seq=1, legacy_ordinal=None, raw_row="row d"
        ),
        ModelSnapshotRow(
            row_id="e", ledger_seq=3, legacy_ordinal=None, raw_row="row e"
        ),
    ]


def _handle(rows: list[ModelSnapshotRow], seq: int, live: str | None = None):
    return HandlerSnapshotManifest().handle(
        ModelSnapshotRequest(snapshot_seq=seq, rows=rows, live_hash=live)
    )


def test_manifest_orders_imported_history_by_ordinal_then_by_ledger_seq() -> None:
    manifest = _handle(_rows(), 2)
    assert manifest.ordered_row_ids == ["a", "b", "d", "c"]
    assert manifest.row_count == 4


def test_manifest_excludes_rows_after_the_snapshot_seq() -> None:
    assert "e" not in _handle(_rows(), 2).ordered_row_ids
    assert "e" in _handle(_rows(), 3).ordered_row_ids


def test_hash_is_independent_of_input_order_and_changes_with_text() -> None:
    forward = _handle(_rows(), 3)
    backward = _handle(list(reversed(_rows())), 3)
    assert forward.ordered_hash == backward.ordered_hash
    altered = _rows()
    altered[0] = ModelSnapshotRow(
        row_id="c", ledger_seq=2, legacy_ordinal=None, raw_row="row C"
    )
    assert _handle(altered, 3).ordered_hash != forward.ordered_hash


def test_restore_matches_live_only_when_hashes_agree() -> None:
    live = _handle(_rows(), 3).ordered_hash
    assert _handle(_rows(), 3, live).matches_live is True
    assert _handle(_rows(), 3, "0" * 64).matches_live is False
    assert _handle(_rows(), 3).matches_live is None


def test_a_restore_missing_a_row_does_not_match_live() -> None:
    live = _handle(_rows(), 3).ordered_hash
    assert _handle(_rows()[:-1], 3, live).matches_live is False


def test_node_is_registered_and_contract_binds_the_handler() -> None:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    package = f"omnimarket.nodes.{NODE}"
    assert pyproject["project"]["entry-points"]["onex.nodes"][NODE] == package
    root = REPO / "src" / "omnimarket" / "nodes" / NODE
    contract = yaml.safe_load((root / "contract.yaml").read_text())
    assert contract["name"] == NODE
    assert contract["handler"]["class"] == "HandlerSnapshotManifest"
    assert contract["event_bus"]["publish_topics"]
