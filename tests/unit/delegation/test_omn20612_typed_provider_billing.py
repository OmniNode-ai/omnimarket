# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20612: PROVIDER_BILLING travels typed across the inference response.

The effect sets ``failure_class`` on ``ModelInferenceResponseData`` and the
orchestrator reads it. The message text no longer classifies a billing refusal.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass as CoreFailureClass,
)

from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass as Failure,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as workflow,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as bus_effect,
)

pytestmark = pytest.mark.unit


def _intent() -> bus_effect.ModelInferenceIntent:
    return bus_effect.ModelInferenceIntent(
        base_url="http://provider.test/v1/chat/completions",
        model="some-model",
        system_prompt="s",
        prompt="p",
        max_tokens=64,
        correlation_id=uuid4(),
    )


def _response_for(
    monkeypatch: pytest.MonkeyPatch, raised: Exception
) -> bus_effect.ModelInferenceResponseData:
    def _raise(*_args: object, **_kwargs: object) -> None:
        raise raised

    monkeypatch.setattr(
        bus_effect.HandlerInferenceIntent, "_call_llm_on_resolved_model", _raise
    )
    return bus_effect.HandlerInferenceIntent().handle(_intent())


def test_effect_sets_the_typed_billing_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _response_for(
        monkeypatch,
        bus_effect.ProviderRefusalError(Failure.PROVIDER_BILLING, "pay up"),
    )

    assert response.failure_class is CoreFailureClass.PROVIDER_BILLING


def test_rewritten_message_is_billing_from_the_typed_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _response_for(
        monkeypatch,
        bus_effect.ProviderRefusalError(Failure.PROVIDER_BILLING, "pay up"),
    )
    rewritten = response.model_copy(update={"error_message": "a reworded sentence"})
    on_the_wire = bus_effect.ModelInferenceResponseData.model_validate_json(
        rewritten.model_dump_json()
    )

    assert (
        workflow._inference_error_failure_class(
            on_the_wire.error_message, typed=on_the_wire.failure_class
        )
        is Failure.PROVIDER_BILLING
    )


def test_message_text_alone_does_not_classify_billing() -> None:
    assert (
        workflow._inference_error_failure_class("provider_billing: pay up")
        is not Failure.PROVIDER_BILLING
    )


def test_a_class_core_does_not_declare_stays_untyped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _response_for(
        monkeypatch,
        bus_effect.ProviderRefusalError(
            Failure.PROVIDER_ACCOUNT_REFUSED, "account suspended"
        ),
    )

    assert response.failure_class is None
    assert (
        workflow._inference_error_failure_class(response.error_message)
        is Failure.PROVIDER_ACCOUNT_REFUSED
    )


def test_orchestrator_handler_holds_no_billing_substring_match() -> None:
    source = Path(workflow.__file__).read_text(encoding="utf-8")

    assert "provider_billing" not in source
    assert "PROVIDER_BILLING.value" not in source
