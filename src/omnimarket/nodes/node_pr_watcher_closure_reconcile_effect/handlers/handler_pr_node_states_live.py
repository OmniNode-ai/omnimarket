# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live merged-state reader of the pull request sweep (OMN-28672).

The contract's identity is resolved at each read, not before: the reader App,
or the declared personal token when the App's refs are absent.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path

from omnimarket.handlers.github_app_installation_token import github_credential
from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.models.model_pr_watcher_closure_reconcile import (
    ModelPrNodeState,
    ModelPrNodeStatesAnswered,
    ModelPrNodeStatesAsk,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.protocols.github_graphql_node_states_reader import (
    GithubGraphqlNodeStatesReader,
)

_PACKAGE = "omnimarket.nodes.node_pr_watcher_closure_reconcile_effect"
_OPERATION = "read_node_states"


class HandlerPrNodeStatesLive:
    """One GraphQL read of the asked ids with the node's own token."""

    def handle(self, request: ModelPrNodeStatesAsk) -> ModelPrNodeStatesAnswered:
        contract = Path(str(files(_PACKAGE).joinpath("contract.yaml")))
        owner = contract_section(contract, "policy", "app_owner")
        credential = github_credential(contract, _OPERATION, repo=f"{owner}/*")
        reader = GithubGraphqlNodeStatesReader(credential.token.get_secret_value())
        return ModelPrNodeStatesAnswered(
            states=dict(reader.read_states(request.node_ids))
        )

    def read_states(
        self, node_ids: Sequence[str]
    ) -> Mapping[str, ModelPrNodeState | None]:
        return self.handle(ModelPrNodeStatesAsk(node_ids=tuple(node_ids))).states


__all__ = ["HandlerPrNodeStatesLive"]
