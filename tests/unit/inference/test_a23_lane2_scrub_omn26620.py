# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 10 (AC122): a provider's text never carries a key.

Failure modes this file catches:
* a key shape the scrubber does not know (``AQ.`` Gemini, ``ub_live_``
  Hopscotch, Z.AI ``id.secret``, ``fw_``, ``hf_``, ``nvapi-``) survives into a
  message, a receipt or the screen;
* a key of no known shape that the provider echoes back survives, because only
  shapes were looked for and never the stored key's own value;
* the scrub eats ordinary text (a short word, a request id) and hides the
  provider's real answer.

Positive control: every sample below is first shown to be absent from the
scrubbed text, and the plain sentence beside them is shown to survive.
"""

from __future__ import annotations

import pytest

from omnimarket.inference.provider_response_error import (
    provider_message_from_text,
    scrub_secrets,
    secrets_from_headers,
)

pytestmark = pytest.mark.unit

_SAMPLES = {
    "gemini AQ": "AQ." + "Ab8RN6" * 6,
    "hopscotch": "ub_live_" + "k3Jd9sLq" * 4,
    "zai id.secret": "0123456789abcdef0123456789abcdef." + "Zz9yXw8vUt7sRq6p",
    "fireworks": "fw_" + "3ZkQpLm8" * 3,
    "huggingface": "hf_" + "aBcDeFgHiJkL" * 3,
    "nvidia": "nvapi-" + "Xy12Ab34Cd56Ef78" * 2,
    "openai sk": "sk-proj-" + "AbCd1234" * 4,
    "google AIza": "AIza" + "SyB3x9Qw" * 3 + "abcd",
}


@pytest.mark.parametrize("shape", sorted(_SAMPLES))
def test_each_key_shape_is_redacted(shape: str) -> None:
    secret = _SAMPLES[shape]
    text = f"Incorrect API key provided: {secret}. Check it at the dashboard."
    scrubbed = scrub_secrets(text)
    assert secret not in scrubbed, shape
    assert "[redacted]" in scrubbed
    assert "Check it at the dashboard." in scrubbed  # the answer is still readable


def test_the_stored_keys_own_value_is_redacted_whatever_its_shape() -> None:
    key = "plainwordkey-9f8e7d6c5b4a"  # no shape any pattern knows
    text = f"The key {key} is not allowed to call this model."
    assert key in scrub_secrets(text)  # control: shapes alone cannot find it
    scrubbed = scrub_secrets(text, secrets=(key,))
    assert key not in scrubbed
    assert "is not allowed to call this model." in scrubbed


def test_a_very_short_secret_is_not_cut_out_of_ordinary_words() -> None:
    assert scrub_secrets("the key is bad", secrets=("key",)) == "the key is bad"


def test_provider_message_scrubs_the_stored_key_too() -> None:
    key = "plainwordkey-9f8e7d6c5b4a"
    body = '{"error": {"message": "bad key plainwordkey-9f8e7d6c5b4a given"}}'
    said = provider_message_from_text(body, secrets=(key,))
    assert said is not None
    assert key not in said
    assert "bad key" in said


def test_secrets_are_read_from_the_headers_a_provider_takes_them_in() -> None:
    headers = {
        "Authorization": "Bearer plainwordkey-9f8e7d6c5b4a",
        "x-api-key": "anthropic-style-key-123456",
        "x-goog-api-key": "google-style-key-123456",
        "Content-Type": "application/json",
    }
    assert set(secrets_from_headers(headers)) == {
        "plainwordkey-9f8e7d6c5b4a",
        "anthropic-style-key-123456",
        "google-style-key-123456",
    }
    assert secrets_from_headers(None) == ()
