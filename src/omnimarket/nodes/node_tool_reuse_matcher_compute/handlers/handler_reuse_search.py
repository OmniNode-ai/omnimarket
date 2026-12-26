# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Search the contract list for a present part and leave a receipt (OMN-28527).

The ranking is the matcher's word overlap between the part's request and a node's name and description: the
first version of the search, not a search by meaning. K is given by the caller from the settings store; an
unread K refuses. A list that is unread or partial gives a receipt that says so, never "nothing found".
"""

from __future__ import annotations

from omnimarket.handlers.word_overlap import similarity
from omnimarket.models.function_generation.model_contract import ModelPartSpec
from omnimarket.models.function_generation.model_look_first import (
    EnumSearchState,
    ModelSearchCandidate,
    ModelSearchReceipt,
)
from omnimarket.models.model_contract_list import EnumListStatus, ModelContractList
from omnimarket.models.model_reuse_search import (
    ModelReuseSearchRequest,
)

POLICY_VERSION = "word-overlap-1"
SCOPE = "src/*/nodes/*/contract.yaml"


def search_state(contracts: ModelContractList, found: int) -> EnumSearchState:
    """Determine search state from contract list status and found count."""
    if contracts.status == EnumListStatus.UNREAD:
        return EnumSearchState.UNREAD
    if contracts.status == EnumListStatus.PARTIAL or contracts.unreadable:
        return EnumSearchState.PARTIAL
    if not contracts.entries:
        return EnumSearchState.UNREAD
    if found == 0:
        return EnumSearchState.COMPLETE_ZERO
    return EnumSearchState.COMPLETE


def _request_text(part: ModelPartSpec) -> str:
    texts = [part.name, *(r.text for r in part.level.requirements)]
    for function in part.functions:
        texts.append(function.name)
        texts.extend(r.text for r in function.requirements)
    return " ".join(texts).replace("_", " ")


class HandlerReuseSearch:
    def handle(self, request: ModelReuseSearchRequest) -> ModelSearchReceipt:
        if request.k is None:
            raise ValueError(
                "the stored K of the search is unread in the settings store"
            )
        contracts = request.contracts
        ranked: list[tuple[float, str, str]] = []
        if contracts.status is not EnumListStatus.UNREAD:
            wanted = _request_text(request.part)
            for entry in contracts.entries:
                score = similarity(
                    wanted,
                    f"{entry.node.replace('_', ' ')} {entry.description}",
                )
                if score > 0:
                    ranked.append((-score, entry.path, entry.node))
        ranked.sort()
        candidates = tuple(
            ModelSearchCandidate(node=node, rank=position, source=path)
            for position, (_, path, node) in enumerate(ranked[: request.k], start=1)
        )
        return ModelSearchReceipt(
            part=request.part.name,
            part_digest=request.part.request_digest(),
            repository=contracts.repository,
            commit=contracts.commit,
            list_digest=contracts.digest(),
            scope=SCOPE,
            policy_version=POLICY_VERSION,
            k=request.k,
            state=search_state(contracts, len(candidates)),
            candidates=candidates,
            unreadable=contracts.unreadable,
        )


__all__ = ["POLICY_VERSION", "SCOPE", "HandlerReuseSearch", "search_state"]
