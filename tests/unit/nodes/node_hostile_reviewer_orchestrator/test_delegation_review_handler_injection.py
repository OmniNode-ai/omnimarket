# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation review adapter receives its handler; the node's binding module builds it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from omnibase_core.validation.validator_contracts_and_di import ValidatorContractsAndDi

from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.container.container_hostile_reviewer import (
    build_delegation_review_inference,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.handlers import (
    handler_delegation_review_inference as adapter_module,
)
from omnimarket.nodes.node_hostile_reviewer_orchestrator.handlers.handler_delegation_review_inference import (
    HandlerDelegationReviewInference,
)

pytestmark = pytest.mark.unit


def test_the_adapter_holds_no_hand_construction() -> None:
    result = ValidatorContractsAndDi().validate(Path(adapter_module.__file__))
    assert "handler_hand_construction" not in [str(i.code) for i in result.issues]


def test_the_binding_module_injects_the_delegate_skill_handler() -> None:
    adapter = build_delegation_review_inference()
    assert isinstance(adapter, HandlerDelegationReviewInference)
    assert isinstance(adapter._resolve_handler(), HandlerDelegateSkill)


def test_the_adapter_builds_no_handler_of_its_own() -> None:
    construct: Callable[..., object] = HandlerDelegationReviewInference
    with pytest.raises(TypeError):
        construct()
