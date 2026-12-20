# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The native Messages body carries no key the Messages API rejects (OMN-27999)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.model_delegation_code_budget import ModelClassSampling
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    _apply_class_sampling,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.anthropic_messages import (
    build_messages_payload,
)
from tests.unit.nodes.node_llm_delegation_call_effect.test_handler_llm_delegation_call import (
    _make_request,
)

_FULL_SAMPLING = ModelClassSampling(
    enable_thinking=False,
    thinking_token_budget=2048,
    top_p=0.8,
    top_k=20,
    min_p=0.0,
    presence_penalty=1.5,
    repetition_penalty=1.05,
)
_ALL_KEYS = {
    "chat_template_kwargs",
    "top_p",
    "top_k",
    "min_p",
    "presence_penalty",
    "repetition_penalty",
    "thinking_token_budget",
    "thinking_budget_tokens",
}


def _options(sampling: ModelClassSampling) -> dict[str, Any]:
    options, _ = _apply_class_sampling({}, "prompt", sampling)
    return options


@pytest.mark.unit
@pytest.mark.parametrize("task_type", ["review", "summarization"])
def test_claude_body_has_no_rejected_key_and_thinking_off_is_native(
    task_type: str,
) -> None:
    options = _options(_FULL_SAMPLING)
    # Control: the overlay does write every rejected key.
    assert set(options) >= _ALL_KEYS
    body = build_messages_payload(
        _make_request(
            model_id="claude-fable-5-1",
            task_type=task_type,
            inference_protocol="anthropic_messages",
            provider_request_options=options,
        )
    )
    assert set(body) == {"model", "max_tokens", "messages", "thinking"}
    assert body["thinking"] == {"type": "disabled"}


@pytest.mark.unit
def test_thinking_on_sends_no_thinking_field_and_a_caller_thinking_is_kept() -> None:
    on = build_messages_payload(
        _make_request(
            model_id="claude-fable-5-1",
            inference_protocol="anthropic_messages",
            provider_request_options=_options(ModelClassSampling(enable_thinking=True)),
        )
    )
    assert "thinking" not in on
    assert "chat_template_kwargs" not in on
    own = build_messages_payload(
        _make_request(
            model_id="claude-fable-5-1",
            inference_protocol="anthropic_messages",
            provider_request_options={
                "thinking": {"type": "adaptive"},
                "chat_template_kwargs": {"enable_thinking": False},
                "output_config": {"effort": "low"},
            },
        )
    )
    assert own["thinking"] == {"type": "adaptive"}
    assert own["output_config"] == {"effort": "low"}


@pytest.mark.unit
def test_unsupported_key_set_is_the_ticket_list() -> None:
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers.anthropic_messages import (
        UNSUPPORTED_OPTION_KEYS,
    )

    assert set(UNSUPPORTED_OPTION_KEYS) == _ALL_KEYS
