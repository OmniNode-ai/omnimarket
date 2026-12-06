# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f2, item 3: no part of a key survives, masked or not.

OpenAI answers a bad key with "Incorrect API key provided: sk-proj-...WxYz". The first
and last characters are still part of the key; the operator's rule is none of it is kept.

Failure modes: a masked form (first chars + dots + last chars, or stars) survives into a
message (F1); the stored reason for a failed test is the provider's sentence (F2); the
scrub eats ordinary words that contain dots (F3).
"""

from __future__ import annotations

import json

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.inference.provider_response_error import (
    ModelProviderResponseError,
    describe_provider_refusal,
    provider_message_from_text,
    scrub_secrets,
)
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup as hms

pytestmark = pytest.mark.unit

_KEYS = {
    "fw": "fw_" + "Q7ab9Zk2" * 4,
    "sk-proj": "sk-proj-" + "AbCd1234" * 5,
    "AQ": "AQ." + "Ab8RN6" * 6,
    "hf": "hf_" + "aBcDeFgHiJkL" * 3,
}


def _masks(key: str) -> list[str]:
    return [
        f"{key[:7]}...{key[-4:]}",
        f"{key[:7]}…{key[-4:]}",
        f"{key[:7]}{'*' * 20}{key[-4:]}",
        f"{key[:4]}...{key[-4:]}",
    ]


@pytest.mark.parametrize("name", sorted(_KEYS))
def test_no_masked_form_of_the_stored_key_survives(name: str) -> None:
    key = _KEYS[name]
    for masked in _masks(key):
        text = (
            f"Incorrect API key provided: {masked}. You can find your key at the page."
        )
        for secrets in ((), (key,)):
            scrubbed = scrub_secrets(text, secrets)
            assert masked not in scrubbed, (masked, secrets)
            assert key[-4:] not in scrubbed, (masked, secrets, scrubbed)
            assert "You can find your key at the page." in scrubbed


def test_a_masked_key_of_no_known_shape_goes_when_the_key_is_known() -> None:
    key = "plainwordkey-9f8e7d6c5b4a"
    text = f"bad key {key[:6]}...{key[-4:]} given"
    assert key[-4:] in scrub_secrets(text)  # control: shapes alone cannot know it
    assert key[-4:] not in scrub_secrets(text, (key,))


def test_ordinary_dots_survive() -> None:
    text = "Wait... then retry in 5 seconds... the model is busy."
    assert scrub_secrets(text, ("plainwordkey-9f8e7d6c5b4a",)) == text


def test_the_in_body_error_message_is_scrubbed() -> None:
    key = _KEYS["fw"]
    error = ModelProviderResponseError(
        message=f"Incorrect API key provided: {key[:6]}...{key[-4:]}"
    )
    assert key[-4:] not in error.as_error_message()


def test_the_provider_text_in_a_refusal_has_no_key_part() -> None:
    key = _KEYS["sk-proj"]
    body = json.dumps(
        {"error": {"message": f"Incorrect API key provided: {key[:8]}...{key[-4:]}."}}
    )
    said = describe_provider_refusal(
        EnumDelegationFailureClass.PROVIDER_AUTH_FAILED,
        status_code=401,
        provider_text=body,
        secrets=(key,),
    )
    assert key[-4:] not in said
    assert key[:8] not in said
    assert key[-4:] not in (provider_message_from_text(body) or "")


def test_the_stored_reason_for_a_rejected_key_is_the_plain_one() -> None:
    key = _KEYS["fw"]
    payload = {
        "terminal_failure_cause": "provider_key_rejected",
        "terminal_failure_reason": f"Incorrect API key provided: {key[:6]}...{key[-4:]}",
        "error_message": f"Key {key[:6]}...{key[-4:]}",
    }
    reason = hms._failure_reason(
        json.dumps({"result": {"terminal_payload": {"payload": payload}}}), "", 1
    )
    assert key[-4:] not in reason
    assert key[:6] not in reason
    assert "Incorrect API key" not in reason
    assert "refused" in reason
