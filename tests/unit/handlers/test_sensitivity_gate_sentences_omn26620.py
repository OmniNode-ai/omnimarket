# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A secret written in ordinary words is sensitive (OMN-26620).

The gate matched a password only as ``password=x`` or ``password: x``, so a
secret given in a sentence reached the local model and was stored in plain text.
Every value here is invented.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.prompt_screening.sensitivity_gate import SensitivityGate
from omnimarket.nodes.node_hook_delegate_effect.handlers.prompt_route import route

pytestmark = pytest.mark.unit

_MIXED = "Sunflower" + "!Router9"
_LOGIN = "Moonlight" + "!Switch7"
_DIGITS = "4829" + "13"
_HEX = "9f8c2b7a" + "4e1d6053bb12aa90"

_LEAKED = {
    "password-is": f"Summarize this text:\nThe admin password is {_MIXED} for the office router.",
    "passcode-is": f"Summarize this text:\nThe door passcode is {_DIGITS} for the back entrance.",
    "login-with": f"Rewrite this paragraph more formally:\nYou can log in as admin with {_LOGIN} on the router page.",
}

_SENTENCES = {
    "plain-word-password": "The wifi password is tangerinesunrise for guests.",
    "was": f"The old password was {_MIXED} until Monday.",
    "owner-between": f"The password for the office router is {_MIXED}.",
    "now-set-to": f"The password is now set to {_MIXED}.",
    "changed-to": f"The password was changed to {_MIXED} yesterday.",
    "not": f"The password is not {_MIXED} any more.",
    "with-password": f"Unlock the archive with the password {_MIXED} today.",
    "as-after": f"We keep the passphrase as {_MIXED} for now.",
    "as-before": f"Use {_MIXED} as the password on the printer.",
    "quoted": 'The passphrase is "correct horse battery staple" for the vault.',
    "passphrase-words": "The passphrase is correct horse battery staple.",
    "pin": "My bank card PIN is " + "7341, please keep it safe.",
    "pin-code": "The PIN code for the alarm is " + "9052.",
    "pin-as": "Enter the PIN as " + "4821 on the keypad.",
    "client-secret": "The client secret is " + "hushhushvalue for the app.",
    "secret": f"The shared secret is {_MIXED} between the two services.",
    "api-key": f"Our api key is {_HEX} for the weather service.",
    "key": f"The key is {_HEX} until Friday.",
    "token": f"The access token is {_HEX} until Friday.",
    "hyphen-digits": "The admin password is " + "hunter2-Blue-42 for the router.",
    "login-slash": f"The router login is admin / {_LOGIN} by default.",
    "username-password": "Sign in with username admin and password " + "swordfish.",
    "ssh-with": f"ssh to the box as root with {_LOGIN} and restart it.",
    "contraction": f"The password's {_MIXED} if you need it.",
    "bare": f"Router password {_MIXED}",
    "owner-with-at": f"The password for bob@corp is {_MIXED}.",
    "pw": f"pw is {_MIXED}",
    "pass-word": f"The pass word is {_MIXED}",
    "wifi-code": f"The Wi-Fi code is {_MIXED}",
    "door-code": "The door code is " + "4829 today.",
    "admin-slash": f"admin / {_LOGIN} gets you into the router",
}

_ORDINARY = {
    "mention": "Users must reset their password every ninety days.",
    "required": "The password is required to open the settings page.",
    "stored": "The password is stored in the vault, not in the code.",
    "too-short": "Show an error when the password is too short.",
    "length": "The password is 8 characters or longer.",
    "policy": "What is a good password policy for a small team?",
    "field": "Add a password field with a show button to the form.",
    "reset-with": "How do I reset a password with the admin console?",
    "as-a": "Treat the password as a secret and never log it.",
    "pin-verb": "Pin the version to 3.12 in the project file.",
    "pin-back": "The PIN is on the back of the welcome letter.",
    "key-prose": "The key is to start early and test often.",
    "primary-key": "The primary key is user_id and the index is unique.",
    "secret-prose": "The secret is patience, as with most gardening.",
    "login-sso": "Log in as admin with your company account.",
    "login-2fa": "Sign in with 2FA before opening the dashboard.",
    "keyboard": "Press the Enter key with your right hand.",
    "passcode-missing": "The passcode is missing from the welcome email.",
    "read-from": "The API key is read from the environment.",
    "safer": "Explain why a passphrase is safer than a password.",
    "cache-key": "The cache key is user:123.",
    "code-on": "The Wi-Fi code is on the fridge door.",
    "hash-name": "Hash the password SHA256 is not enough on its own.",
}


@pytest.mark.parametrize("name", sorted(_LEAKED))
def test_leaked_prompts_are_sensitive(name: str) -> None:
    assert SensitivityGate().check(_LEAKED[name]).is_sensitive, name


@pytest.mark.parametrize("name", sorted(_SENTENCES))
def test_secret_in_a_sentence_is_sensitive(name: str) -> None:
    assert SensitivityGate().check(_SENTENCES[name]).is_sensitive, name


@pytest.mark.parametrize("name", sorted(_ORDINARY))
def test_mentioning_a_secret_without_its_value_is_not_sensitive(name: str) -> None:
    result = SensitivityGate().check(_ORDINARY[name])
    assert not result.is_sensitive, (name, result.reasons)


@pytest.mark.parametrize(
    "prompt",
    [
        "Summarize this text:\nUsers must reset their password every ninety days, and the help desk can assist.",
        "Rewrite this paragraph more formally:\nThe password is required to open the page. Keep it long.",
    ],
)
def test_ordinary_prompts_about_passwords_are_still_delegated(prompt: str) -> None:
    assert not SensitivityGate().check(prompt).is_sensitive
    assert route(prompt).outcome is None


def test_a_long_hostile_input_is_checked_quickly() -> None:
    import time

    text = ("password for " + "a " * 4000 + "log in as admin with " * 200) * 3
    started = time.monotonic()
    SensitivityGate().check(text)
    assert time.monotonic() - started < 2.0
