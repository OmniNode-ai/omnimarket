# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read many pull requests, split by this node's own batch size (OMN-28672).

The caller hands over the whole list and knows no size. A batch that fails is
unread for exactly its own ids, and the batches behind it are still asked.
"""

from __future__ import annotations

import logging
from importlib.resources import files
from pathlib import Path
from typing import cast

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.model_pr_sweep_conclusion import (
    ModelPrMergedRead,
    ModelPrNodeStatesBatchedRequest,
    ModelPrNodeStatesBatchedResult,
)
from omnimarket.nodes.contract_topics import contract_section
from omnimarket.protocols.protocol_pr_sweep_merged_reader import (
    ProtocolPrSweepMergedReader,
)

logger = logging.getLogger(__name__)

_PACKAGE = "omnimarket.nodes.node_pr_watcher_closure_reconcile_effect"


class HandlerPrNodeStatesBatched:
    """The reader is resolved from the container (ProtocolPrSweepMergedReader)."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelPrNodeStatesBatchedRequest
    ) -> ModelPrNodeStatesBatchedResult:
        if not request.node_ids:
            return ModelPrNodeStatesBatchedResult(reads=())
        reader_key: type[object] = ProtocolPrSweepMergedReader
        reader = cast(
            "ProtocolPrSweepMergedReader", self._container.get_service(reader_key)
        )
        contract = Path(str(files(_PACKAGE).joinpath("contract.yaml")))
        size = int(str(contract_section(contract, "policy", "batch_size")))
        reads: list[ModelPrMergedRead] = []
        for start in range(0, len(request.node_ids), size):
            batch = request.node_ids[start : start + size]
            try:
                states = reader.read_states(batch)
                for node_id in batch:
                    state = states.get(node_id)
                    if state is None:
                        continue
                    reads.append(
                        ModelPrMergedRead(
                            node_id=state.node_id,
                            repo=state.repository,
                            pr_number=state.pr_number,
                            target_branch=state.base_ref_name,
                            state=state.state,
                            merged_at=state.merged_at,
                        )
                    )
            except Exception:
                logger.exception("batched PR state read failed for %d ids", len(batch))
        return ModelPrNodeStatesBatchedResult(reads=tuple(reads))


__all__ = ["HandlerPrNodeStatesBatched"]
