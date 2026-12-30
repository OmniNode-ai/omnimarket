# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every reason a customer's own key can fail for says what to do next (OMN-20555).

The words cross infra's error sanitizer, which blanks a message holding a word such
as ``secret``; advice that would blank its message is dropped. On dev the advice for
a model the provider refuses held one, so the customer read a code and nothing else.
"""

from __future__ import annotations

import pytest
from omnibase_infra.utils.util_error_sanitization import sanitize_error_message

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.provider_refusal_classification import (
    describe_provider_refusal,
)
from omnimarket.handlers.routing.byok_model_discovery import model_not_chosen_message

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("failure_class", "status", "advice"),
    [
        (EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND, 404, "--model"),
        (EnumDelegationFailureClass.PROVIDER_BILLING, 402, "add credits"),
        (EnumDelegationFailureClass.PROVIDER_AUTH_FAILED, 401, "Replace it"),
        (EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED, 403, "check the account"),
    ],
)
def test_a_refusal_says_what_to_do(
    failure_class: EnumDelegationFailureClass, status: int, advice: str
) -> None:
    said = describe_provider_refusal(
        failure_class, status_code=status, provider_text=None, model_id="vendor/model"
    )
    assert f"HTTP {status}" in said
    assert "vendor/model" in said
    assert advice in said


def test_a_key_with_no_chosen_model_says_what_to_do_past_the_sanitizer() -> None:
    said = sanitize_error_message(Exception(model_not_chosen_message("openrouter")))
    assert "BYOK_MODEL_NOT_CHOSEN" in said
    assert "--model" in said
