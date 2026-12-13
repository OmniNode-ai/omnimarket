# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the work-ledger snapshot manifest."""

from pathlib import Path

from .handlers.handler_snapshot_manifest import HandlerSnapshotManifest


class NodeWorkLedgerSnapshotCompute(HandlerSnapshotManifest):
    """Declarative entry point for the snapshot manifest."""

    contract_path = Path(__file__).with_name("contract.yaml")
