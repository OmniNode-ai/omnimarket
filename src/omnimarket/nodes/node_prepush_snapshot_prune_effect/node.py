# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pre-push snapshot prune effect: bound the snapshot cache after a prepare (OMN-24613)."""

from pathlib import Path

from .handlers.handler_prepush_snapshot_prune import HandlerPrepushSnapshotPrune


class NodePrepushSnapshotPruneEffect(HandlerPrepushSnapshotPrune):
    """Declarative entry point for the snapshot cache prune."""

    contract_path = Path(__file__).with_name("contract.yaml")
