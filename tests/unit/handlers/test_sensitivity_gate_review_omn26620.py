# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Phrasings a review found the gate still got wrong (OMN-26620).

Every value here is invented.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from tests.unit.handlers.gate_growth_timing import (
    SIZE_STEP,
    assert_time_grows_in_step,
)

pytestmark = pytest.mark.unit

_MIXED = "Sunflower" + "!Router9"
_SHORT = "Hunter2" + "!"

_SECRETS = {
    "set-to": f"Set the password to {_MIXED} on the router.",
    "reset-to": f"Reset the password to {_MIXED}",
    "reset-to-word": "Reset the password to " + "tangerine.",
    "changed-owner-to": f"I changed the password for the printer to {_MIXED} today.",
    "update-key-to": "Update the api key to " + "9f8c2b7a4e1d6053.",
    "plural": f"The admin passwords are {_SHORT}",
    "equals": f"The password equals {_MIXED}",
    "equal-to": f"The password is equal to {_MIXED}",
    "reads": f"The password on the sticker reads {_MIXED}",
    "remains": f"The password remains {_MIXED}",
    "becomes": f"After Monday the password becomes {_MIXED}",
    "ends-ing": "The password is " + "swimming.",
    "ends-ly": "The password is " + "butterfly for guests.",
    "ends-ion": "The password is " + "champion",
    "short-digits": "The password is " + "123.",
    "short-digits-more": "The password is " + "42 and the user is admin.",
    "escaped-quote": 'The password is \\"' + _SHORT + '\\" for now.',
    "json-encoded": json.dumps({"command": f'echo the password is "{_SHORT}"'}),
}

_ORDINARY = {
    "hyphen-length": "The password is 16-characters long.",
    "length": "The password is 8 to 64 characters.",
    "or-more": "The password is 12 or more characters.",
    "algorithm": "The key is AES256GCM and the mode is authenticated.",
    "signed": "The token is HS256-signed before it is returned.",
    "hashed": "The password is SHA256-hashed on the server.",
    "set-expire": "Set the password to expire after ninety days.",
    "reset-continue": "Reset your password to continue.",
    "set-something": "Change the password to something stronger.",
    "passwords-hashed": "Passwords are hashed with bcrypt.",
    "passwords-salted": "All passwords are salted.",
    "salted-with": "The password is salted with a random value.",
    "compound": "The password is auto-generated.",
    "remains-same": "The password remains unchanged after the upgrade.",
    "becomes-invalid": "The old password becomes invalid at midnight.",
    "keys-are": "The keys are on the hook by the door.",
    "usually": "The password is usually stored in the vault.",
    "entered-twice": "The password is entered twice.",
    "checked-against": "The password is checked against a breach list.",
}


@pytest.mark.parametrize("name", sorted(_SECRETS))
def test_reviewed_secret_is_sensitive(name: str) -> None:
    assert SensitivityGate().check(_SECRETS[name]).is_sensitive, name


@pytest.mark.parametrize("name", sorted(_ORDINARY))
def test_reviewed_ordinary_prompt_is_not_sensitive(name: str) -> None:
    result = SensitivityGate().check(_ORDINARY[name])
    assert not result.is_sensitive, (name, result.reasons)


def test_backslashes_and_set_verbs_time_grows_in_step() -> None:
    def text(backslashes: int, sets: int) -> str:
        return "\\" * backslashes + "set the password for a " * sets

    assert_time_grows_in_step(
        text(20000 // SIZE_STEP, 2000 // SIZE_STEP), text(20000, 2000)
    )
