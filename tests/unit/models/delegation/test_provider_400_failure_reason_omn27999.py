# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A provider 400 keeps its error type and message in the failed terminal (OMN-27999)."""

from __future__ import annotations

from uuid import UUID

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
    ModelDelegateSkillFailed,
    ModelDelegateSkillResponse,
    delegate_skill_terminal_from_response,
)

_RECORDED_400 = (
    "Client error '400 Bad Request' for url 'https://api.anthropic.example/v1/messages' "
    '| provider response: {"type":"error","error":{"type":"invalid_request_error",'
    '"message":"chat_template_kwargs: Extra inputs are not permitted"},'
    '"request_id":"req_011CZ"}'
)


def _failed(attempt_error: str) -> ModelDelegateSkillResponse:
    return ModelDelegateSkillResponse(
        status="failed",
        correlation_id=UUID("3f9d2c17-8b4a-4e51-9a26-7c0d5e1b8f34"),
        task_type="review",
        quality_gate_passed=False,
        attempts_count=1,
        attempts=[
            ModelDelegateSkillAttemptRecord(
                tier="cloud",
                backend_id="claude-api-fable",
                model_id="claude-fable-5-1",
                quality_gate_passed=False,
                error_message=attempt_error,
            )
        ],
    )


@pytest.mark.unit
def test_provider_400_terminal_reason_names_error_type_and_message() -> None:
    terminal = delegate_skill_terminal_from_response(_failed(_RECORDED_400))
    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert "invalid_request_error" in terminal.error_message
    assert (
        "chat_template_kwargs: Extra inputs are not permitted" in terminal.error_message
    )


@pytest.mark.unit
def test_provider_400_terminal_reason_has_secrets_removed() -> None:
    key = "sk-" + "ant-api03-" + "A" * 24
    body = _RECORDED_400.replace(
        "Extra inputs are not permitted", f"bad key {key} Extra inputs"
    )
    terminal = delegate_skill_terminal_from_response(_failed(body))
    assert "invalid_request_error" in terminal.error_message
    assert key not in terminal.error_message
    assert "[redacted]" in terminal.error_message


@pytest.mark.unit
def test_attempt_without_provider_body_names_the_attempts_own_words() -> None:
    terminal = delegate_skill_terminal_from_response(_failed("endpoint down"))
    assert terminal.error_message == (
        "delegation ended as provider_error; its last attempt reported: endpoint down"
    )


@pytest.mark.unit
def test_an_attempts_own_words_have_secrets_removed() -> None:
    key = "sk-" + "ant-api03-" + "A" * 24
    terminal = delegate_skill_terminal_from_response(_failed(f"refused key {key}"))
    assert "refused key" in terminal.error_message
    assert key not in terminal.error_message
