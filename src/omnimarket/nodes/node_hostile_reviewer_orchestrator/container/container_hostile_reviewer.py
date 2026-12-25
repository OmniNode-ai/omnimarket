# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that binds the hostile reviewer's handlers."""

from omnimarket.models.model_fable_review_gate import (
    ModelFableReviewGateOverlay,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_fable_review_gate_compute.handlers.handler_fable_review_gate import (
    HandlerFableReviewGate,
)
from omnimarket.nodes.node_github_diff_effect.handlers.handler_github_diff import (
    HandlerGithubDiffEffect,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.handlers.handler_delegation_review_inference import (
    HandlerDelegationReviewInference,
)
from omnimarket.nodes.node_review_prompt_builder_compute.handlers.handler_prompt_builder_compute import (
    HandlerPromptBuilderCompute,
)
from omnimarket.nodes.node_review_response_parser_compute.handlers.handler_response_parser_compute import (
    HandlerResponseParserCompute,
)


def build_delegation_review_inference() -> HandlerDelegationReviewInference:
    """The review adapter over the delegation node's handler, injected."""
    return HandlerDelegationReviewInference(HandlerDelegateSkill())


def build_github_diff_effect() -> HandlerGithubDiffEffect:
    """The effect that resolves a review target's diff."""
    return HandlerGithubDiffEffect()


def build_prompt_builder() -> HandlerPromptBuilderCompute:
    """The compute that builds the per-route adversarial prompts."""
    return HandlerPromptBuilderCompute()


def build_response_parser() -> HandlerResponseParserCompute:
    """The compute that parses model replies into findings."""
    return HandlerResponseParserCompute()


def build_fable_review_gate(
    overlay: ModelFableReviewGateOverlay,
) -> HandlerFableReviewGate:
    """The Fable review gate armed by the given overlay."""
    return HandlerFableReviewGate(overlay=overlay)
