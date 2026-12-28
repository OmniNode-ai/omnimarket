# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live merged-state reader of the pull request sweep (OMN-28672).

The contract's token is resolved at the first read, not before.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path

from omnimarket.inference.secret_store_resolver import resolve_api_key
from omnimarket.nodes.contract_topics import contract_secret_ref
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.models.model_pr_watcher_closure_reconcile import (
    ModelPrNodeState,
    ModelPrNodeStatesAnswered,
    ModelPrNodeStatesAsk,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.protocols.github_graphql_node_states_reader import (
    GithubGraphqlNodeStatesReader,
)

_PACKAGE = "omnimarket.nodes.node_pr_watcher_closure_reconcile_effect"


class HandlerPrNodeStatesLive:
    """One GraphQL read of the asked ids with the node's own token."""

    def handle(self, request: ModelPrNodeStatesAsk) -> ModelPrNodeStatesAnswered:
        contract = Path(str(files(_PACKAGE).joinpath("contract.yaml")))
        ref = contract_secret_ref(contract, "GITHUB_TOKEN")
        resolved = resolve_api_key(
            ref,
            env_var_fallback=ref,
        )
        if resolved is None:
            raise RuntimeError(f"secret reference {ref!r} resolved to nothing")
        reader = GithubGraphqlNodeStatesReader(resolved.get_secret_value())
        return ModelPrNodeStatesAnswered(
            states=dict(reader.read_states(request.node_ids))
        )

    def read_states(
        self, node_ids: Sequence[str]
    ) -> Mapping[str, ModelPrNodeState | None]:
        return self.handle(ModelPrNodeStatesAsk(node_ids=tuple(node_ids))).states


__all__ = ["HandlerPrNodeStatesLive"]
