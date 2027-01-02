# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation request this node publishes for one planner job."""

from __future__ import annotations

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)


class ModelPlannerDelegationRequest(ModelDelegateSkillRequest):
    """A delegation request with no field of its own.

    The runtime picks the topic of a returned event by its class name in the contract's
    ``published_events``, so the node states its outgoing request as a class it owns. The
    payload on the wire is that of ``ModelDelegateSkillRequest``.
    """


__all__: list[str] = ["ModelPlannerDelegationRequest"]
