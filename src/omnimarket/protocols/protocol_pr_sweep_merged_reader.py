# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Container key of the merged-state reader of the pull request sweep (OMN-28672)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.models.model_pr_watcher_closure_reconcile import (
    ModelPrNodeState,
)


@runtime_checkable
class ProtocolPrSweepMergedReader(Protocol):
    """Read pull request states by node id in one call; a failed call raises."""

    def read_states(
        self, node_ids: Sequence[str]
    ) -> Mapping[str, ModelPrNodeState | None]: ...


__all__ = ["ProtocolPrSweepMergedReader"]
