# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read many pull requests, split by this node's own batch size (OMN-28672).

The caller hands over the whole list and knows no size. A batch that fails is
unread for exactly its own ids, and the batches behind it are still asked.
"""

from __future__ import annotations

import logging

from omnimarket.inference.secret_store_resolver import resolve_api_key
from omnimarket.models.model_pr_sweep_conclusion import (
    ModelPrMergedRead,
    ModelPrNodeStatesBatchedRequest,
    ModelPrNodeStatesBatchedResult,
)
from omnimarket.nodes.contract_topics import contract_secret_ref
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.handlers.handler_pr_watcher_closure_reconcile import (
    CONTRACT_PATH,
    load_policy,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.protocols.github_graphql_node_states_reader import (
    GithubGraphqlNodeStatesReader,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.protocols.protocol_pr_node_state_reader import (
    ProtocolPrNodeStateReader,
)

logger = logging.getLogger(__name__)


class HandlerPrNodeStatesBatched:
    """Without an injected reader, the GraphQL reader with the contract's token."""

    def __init__(self, reader: ProtocolPrNodeStateReader | None = None) -> None:
        self._reader = reader

    def handle(
        self, request: ModelPrNodeStatesBatchedRequest
    ) -> ModelPrNodeStatesBatchedResult:
        size = int(load_policy()["batch_size"])
        reads: list[ModelPrMergedRead] = []
        for start in range(0, len(request.node_ids), size):
            batch = request.node_ids[start : start + size]
            try:
                states = self._resolve_reader().read_states(batch)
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

    def _resolve_reader(self) -> ProtocolPrNodeStateReader:
        if self._reader is not None:
            return self._reader
        ref = contract_secret_ref(CONTRACT_PATH, "GITHUB_TOKEN")
        secret = resolve_api_key(ref, env_var_fallback=ref)
        if secret is None:
            raise RuntimeError(f"secret reference {ref!r} resolved to nothing")
        return GithubGraphqlNodeStatesReader(secret.get_secret_value())


__all__ = ["HandlerPrNodeStatesBatched"]
