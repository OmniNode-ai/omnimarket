# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Admit a swarm's agents by parent, then its handoff tokens by narrowing only.

Agents are admitted outward from the root, so an agent whose parent is not admitted never is. A token
is judged against what its parent holds: the root's own fields, or the parent's accepted token. Sibling
budgets share the parent's budget, taken in the order the agents were admitted.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from uuid import UUID

from omnimarket.models.broker_acl import EnumAclPattern, ModelBrokerAclGrant
from omnimarket.models.swarm_custody import (
    EnumSwarmCustodyRefusal,
    ModelHandoffToken,
    ModelSwarmAgent,
    ModelSwarmCustodyRefusal,
    ModelSwarmRoot,
    derive_agent_id,
)

from ..models.model_swarm_custody_request import ModelSwarmCustodyRequest
from ..models.model_swarm_custody_result import ModelSwarmCustodyResult


def _covers(held: ModelBrokerAclGrant, asked: ModelBrokerAclGrant) -> bool:
    if (held.resource_type, held.operation) != (asked.resource_type, asked.operation):
        return False
    if held == asked:
        return True
    # A literal "*" is the broker's every-name wildcard, which no prefix covers.
    if asked.pattern is EnumAclPattern.LITERAL and asked.name == "*":
        return False
    return held.pattern is EnumAclPattern.PREFIXED and asked.name.startswith(held.name)


def _within(
    asked: Iterable[ModelBrokerAclGrant], held: tuple[ModelBrokerAclGrant, ...]
) -> bool:
    return all(any(_covers(h, a) for h in held) for a in asked)


def _refusal(code: EnumSwarmCustodyRefusal, agent_id: UUID) -> ModelSwarmCustodyRefusal:
    return ModelSwarmCustodyRefusal(code=code, agent_id=agent_id)


def _admit_agents(
    root_id: UUID, agents: tuple[ModelSwarmAgent, ...]
) -> tuple[dict[UUID, ModelSwarmAgent], list[ModelSwarmCustodyRefusal]]:
    refusals: list[ModelSwarmCustodyRefusal] = []
    children: dict[UUID, list[ModelSwarmAgent]] = {}
    seen: set[UUID] = set()
    for agent in agents:
        if agent.agent_id != derive_agent_id(agent.parent_id, agent.name):
            code = EnumSwarmCustodyRefusal.AGENT_ID_MISMATCH
        elif agent.agent_id in seen:
            code = EnumSwarmCustodyRefusal.DUPLICATE_AGENT
        else:
            seen.add(agent.agent_id)
            children.setdefault(agent.parent_id, []).append(agent)
            continue
        refusals.append(_refusal(code, agent.agent_id))

    admitted: dict[UUID, ModelSwarmAgent] = {}
    frontier = [root_id]
    for parent_id in frontier:
        for agent in children.pop(parent_id, []):
            admitted[agent.agent_id] = agent
            frontier.append(agent.agent_id)
    refusals.extend(
        _refusal(EnumSwarmCustodyRefusal.UNKNOWN_PARENT, agent.agent_id)
        for orphans in children.values()
        for agent in orphans
    )
    return admitted, refusals


def _admit_tokens(
    root: ModelSwarmRoot,
    admitted: dict[UUID, ModelSwarmAgent],
    request: ModelSwarmCustodyRequest,
) -> tuple[list[UUID], list[ModelSwarmCustodyRefusal]]:
    refusals: list[ModelSwarmCustodyRefusal] = []
    offered: dict[UUID, ModelHandoffToken] = {}
    for token in request.tokens:
        if token.agent_id not in admitted:
            code = EnumSwarmCustodyRefusal.UNKNOWN_AGENT
        elif token.agent_id in offered:
            code = EnumSwarmCustodyRefusal.DUPLICATE_TOKEN
        else:
            offered[token.agent_id] = token
            continue
        refusals.append(_refusal(code, token.agent_id))

    accepted: dict[UUID, ModelHandoffToken] = {}
    spent: dict[UUID, Decimal] = {}
    # admitted is in root-outward order, so a parent's token is judged before its child's.
    for agent_id, agent in admitted.items():
        offer = offered.get(agent_id)
        if offer is None:
            continue
        held = (
            root if agent.parent_id == root.root_id else accepted.get(agent.parent_id)
        )
        codes: list[EnumSwarmCustodyRefusal] = []
        if offer.parent_id != agent.parent_id:
            codes.append(EnumSwarmCustodyRefusal.WRONG_ISSUER)
        elif held is None:
            codes.append(EnumSwarmCustodyRefusal.PARENT_HOLDS_NO_TOKEN)
        else:
            if offer.expires_at <= request.as_of:
                codes.append(EnumSwarmCustodyRefusal.TOKEN_EXPIRED)
            if not _within(offer.scope, held.scope):
                codes.append(EnumSwarmCustodyRefusal.SCOPE_WIDENED)
            total = spent.get(agent.parent_id, Decimal(0)) + offer.budget_lane_hours
            if total > held.budget_lane_hours:
                codes.append(EnumSwarmCustodyRefusal.BUDGET_WIDENED)
            if offer.expires_at > held.expires_at:
                codes.append(EnumSwarmCustodyRefusal.EXPIRY_WIDENED)
        if codes:
            refusals.extend(_refusal(code, agent_id) for code in codes)
            continue
        accepted[agent_id] = offer
        spent[agent.parent_id] = (
            spent.get(agent.parent_id, Decimal(0)) + offer.budget_lane_hours
        )
    return list(accepted), refusals


class HandlerSwarmCustody:
    def handle(self, request: ModelSwarmCustodyRequest) -> ModelSwarmCustodyResult:
        root = request.root
        if root.expires_at <= request.as_of:
            return ModelSwarmCustodyResult(
                root_id=root.root_id,
                refusals=(
                    _refusal(EnumSwarmCustodyRefusal.ROOT_EXPIRED, root.root_id),
                ),
            )
        admitted, agent_refusals = _admit_agents(root.root_id, request.agents)
        accepted, token_refusals = _admit_tokens(root, admitted, request)
        return ModelSwarmCustodyResult(
            root_id=root.root_id,
            admitted_agent_ids=tuple(admitted),
            accepted_token_agent_ids=tuple(accepted),
            refusals=(*agent_refusals, *token_refusals),
        )
