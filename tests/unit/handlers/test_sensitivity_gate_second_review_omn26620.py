# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Leaks and false blocks a second review found in the gate (OMN-26620).

Every value here is invented.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from tests.unit.handlers.gate_growth_timing import (
    SIZE_STEP,
    assert_time_grows_in_step,
)

pytestmark = pytest.mark.unit

_PW = "The password is "

_SECRETS = {
    # Every part of a hyphenated value is looked at, not only the last.
    "hyphen-last-ing": _PW + "orange-cat-sleeping",
    "passphrase-hyphen": "The passphrase is " + "purple-elephant-jumping",
    "hyphen-last-listed": _PW + "orange-cat-simple",
    # A long number is still a number.
    "thirteen-digits": _PW + "1234567890123",
    "forty-digits": _PW + "1234567890" * 4,
    "long-pin": "The PIN is " + "1234567890123",
    # Letters and digits are not an algorithm name.
    "prefix-rs": "The key is " + "rs1234",
    "prefix-ps": "The token is " + "ps4444",
    "prefix-api-key": "The api key is " + "rs1234",
    "prefix-signed": "The token is " + "ps4444-signed",
    "description-shaped": _PW + "hunter22-based",
}

_ORDINARY = {
    "verified": _PW + "verified.",
    "protected-and-verified": _PW + "protected and is verified.",
    "prevent": "Change your password to prevent attacks.",
    "protect": "Change your password to protect your account.",
    "improve": "Change your password to improve security.",
    "avoid": "Reset your password to avoid a lockout.",
    "case-sensitive": _PW + "case-sensitive.",
    "auto-generated": _PW + "auto-generated.",
    "user-defined": _PW + "user-defined.",
    "aes": "The key is AES-256-GCM in transit.",
    "rsa": "The key is RSA2048 and rotates yearly.",
    "sha": "The token is SHA-256-hashed before storage.",
    "chacha": "The key is ChaCha20-Poly1305 for the session.",
    "base64": "The token is base64-encoded.",
}


@pytest.mark.parametrize("name", sorted(_SECRETS))
def test_second_review_secret_is_sensitive(name: str) -> None:
    assert SensitivityGate().check(_SECRETS[name]).is_sensitive, name


@pytest.mark.parametrize("name", sorted(_ORDINARY))
def test_second_review_ordinary_prompt_is_not_sensitive(name: str) -> None:
    result = SensitivityGate().check(_ORDINARY[name])
    assert not result.is_sensitive, (name, result.reasons)


def test_long_digit_runs_time_grows_in_step() -> None:
    def text(pairs: int, nines: int) -> str:
        return ("The PIN is " + "1-" * pairs + "x ") * 5 + _PW + "9" * nines + "x"

    assert_time_grows_in_step(
        text(5000 // SIZE_STEP, 20000 // SIZE_STEP), text(5000, 20000)
    )
