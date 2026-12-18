# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that binds the hostile reviewer's delegation route to its handler."""

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.handlers.handler_delegation_review_inference import (
    HandlerDelegationReviewInference,
)


def build_delegation_review_inference() -> HandlerDelegationReviewInference:
    """The review adapter over the delegation node's handler, injected."""
    return HandlerDelegationReviewInference(HandlerDelegateSkill())
