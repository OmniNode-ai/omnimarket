# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden-chain test for node_review_prompt_builder_compute (OMN-13210 / B1).

Request -> COMPUTE result chain: a prompt-build request yields a typed
ModelPromptBuilderOutput with a non-empty (system, user) prompt pair.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
import yaml

import omnimarket.nodes.node_review_prompt_builder_compute as _prompt_builder_node_pkg
from omnimarket.nodes.node_review_prompt_builder_compute.handlers.handler_prompt_builder_compute import (
    HandlerPromptBuilderCompute,
)
from omnimarket.nodes.node_review_prompt_builder_compute.models.model_review_prompt_builder import (
    ModelReviewPromptBuilderRequest,
)
from omnimarket.review.prompt_builder import ModelPromptBuilderOutput

_CONTRACT_PATH = Path(_prompt_builder_node_pkg.__file__).parent / "contract.yaml"


@pytest.mark.unit
def test_contract_declares_prompt_builder_terminal_event_topics() -> None:
    """The node's declared output states are the two prompt-build event topics.

    Covers the contract-declared output states for state-coverage: the success
    and failure terminal events plus the published-topic set.
    """
    contract = yaml.safe_load(_CONTRACT_PATH.read_text())
    terminal_events = contract["runtime_dispatch"]["terminal_events"]
    assert terminal_events["success"] == "onex.evt.omnimarket.review-prompt-built.v1"
    assert (
        terminal_events["failure"]
        == "onex.evt.omnimarket.review-prompt-build-failed.v1"
    )
    assert set(contract["event_bus"]["publish_topics"]) == {
        "onex.evt.omnimarket.review-prompt-built.v1",
        "onex.evt.omnimarket.review-prompt-build-failed.v1",
    }


@pytest.mark.unit
def test_golden_chain_prompt_build() -> None:
    cid = uuid4()
    output = HandlerPromptBuilderCompute().handle(
        ModelReviewPromptBuilderRequest(
            correlation_id=cid,
            prompt_template_id="adversarial_reviewer_pr",
            context_content="diff --git a/foo.py\n+x = 1",
            model_context_window=32_000,
        )
    )
    assert isinstance(output, ModelPromptBuilderOutput)
    assert output.system_prompt
    assert "diff --git" in output.user_prompt


@pytest.mark.unit
def test_golden_chain_prompt_build_truncates_large_content() -> None:
    big = "x" * 500_000
    output = HandlerPromptBuilderCompute().handle(
        ModelReviewPromptBuilderRequest(
            correlation_id=uuid4(),
            prompt_template_id="adversarial_reviewer_pr",
            context_content=big,
            model_context_window=8_000,
        )
    )
    assert isinstance(output, ModelPromptBuilderOutput)
    assert output.truncated is True
