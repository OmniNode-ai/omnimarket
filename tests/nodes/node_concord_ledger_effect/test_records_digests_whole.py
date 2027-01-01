# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Commits and digests are recorded whole; secrets stay withheld."""

from __future__ import annotations

import random
import re
import string

import pytest

from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    withhold_logins,
)

pytestmark = pytest.mark.unit

_HEX = "0123456789abcdef"
_ALNUM = string.ascii_letters + string.digits


def _made_up(alphabet: str, length: int, seed: int) -> str:
    draw = random.Random(seed)
    return "".join(draw.choice(alphabet) for _ in range(length))


@pytest.mark.parametrize(
    "text",
    [
        "REVISE " + _made_up(_HEX, 40, 101),
        "that " + _made_up(_HEX, 40, 108) + " ok",
        "first line\n" + _made_up(_HEX, 40, 102),
        _made_up(_HEX, 40, 103),
        "[" + _made_up(_HEX, 40, 104) + "]",
        "checks.sha256 is " + _made_up(_HEX, 64, 105),
        "checks.sha256 is "
        + _made_up(_HEX, 64, 106)
        + " and "
        + _made_up(_HEX, 64, 107),
        "write_authorization.py:52-154, next",
    ],
)
def test_records_digests_whole_unchanged(text: str) -> None:
    assert withhold_logins(text) == (text, 0)


@pytest.mark.parametrize(
    "text",
    [
        "token " + _made_up(_HEX, 40, 201),
        "api_key=" + _made_up(_HEX, 40, 202),
        "the secret is " + _made_up(_HEX, 40, 203),
        "password: " + _made_up(_HEX, 64, 204),
        "Authorization: Bearer " + _made_up(_HEX, 64, 205),
        "value is " + _made_up(_HEX, 32, 206),
        "REVISE " + _made_up(_HEX, 48, 207),
        "password: " + _made_up(_ALNUM, 12, 208),
    ],
)
def test_records_digests_whole_withheld(text: str) -> None:
    result, count = withhold_logins(text)
    assert count == 1
    assert result != text


def test_records_digests_whole_secret_on_previous_line_does_not_count() -> None:
    text = "token\n" + _made_up(_HEX, 40, 301)
    assert withhold_logins(text) == (text, 0)


_WITHHELD = r"\[withheld login or key: chars=\d+ sha256=[0-9a-f]{64}\]"


@pytest.mark.parametrize(
    "name",
    [
        "password.txt",
        "api_key.json",
        "token.txt",
        "db_password.yaml",
        "smtp_password.sh",
    ],
)
@pytest.mark.parametrize("gap", ["", " ", "\n"])
def test_records_digests_whole_value_after_a_file_name_is_withheld(
    name: str, gap: str
) -> None:
    value = _made_up(_ALNUM, 10, 401) + "-x"
    result, count = withhold_logins(f"see {name}:{gap}{value} there")
    assert count == 1
    assert value not in result
    assert re.fullmatch(rf"see {re.escape(name)}:{gap}{_WITHHELD} there", result)


@pytest.mark.parametrize(
    "text",
    [
        "token_meter.py:52",
        "token_meter.py:52-154, next",
        "token_meter.py:277\u2013285, 300",
        "token_meter.py:12,40:3).",
        "`token_meter.py:52`",
    ],
)
def test_records_digests_whole_line_numbers_after_a_file_name_stay(text: str) -> None:
    assert withhold_logins(text) == (text, 0)


@pytest.mark.parametrize(
    "text",
    [
        "password.txt: 48213",
        "password.txt:48213",
        "token_meter.py: 48213",
        "token_meter.py:482131",
        "token_meter.py=48213",
        "password:48213",
    ],
)
def test_records_digests_whole_digits_that_are_no_line_number_are_withheld(
    text: str,
) -> None:
    _, count = withhold_logins(text)
    assert count == 1


@pytest.mark.parametrize("length", [40, 64])
@pytest.mark.parametrize(
    "before",
    [
        "client_secret ",
        "SECRET_KEY is ",
        "clientSecret ",
        "apiKey2 is ",
        "HMAC_SECRET is ",
        "the keys are ",
        "tokens are ",
        "our secrets, ",
        "credentials ",
        "the passphrase is ",
        "the secret that we gave to the second machine on Tuesday is ",
        "the token of the head office is ",
        "secretkey ",
        "the privatekey is ",
        "accesskey ",
        "signingkey ",
        "authtoken ",
        "accesstoken is ",
        "apisecret ",
        "clientsecret ",
        "APISECRET ",
        "secretaccesskey ",
        "dbpassword ",
        "signingsecret ",
        "sessionkeys are ",
        "the secret, e.g. ",
        "the secret v2. ",
        "the secret, e.g. the old one ",
        "the secret v2. is ",
        "Here is the secret. ",
        "the token (2) - ",
        "the secret key:\n",
        "the secret is due:\n",
    ],
)
def test_records_digests_whole_secret_named_in_the_sentence_is_withheld(
    before: str, length: int
) -> None:
    value = _made_up(_HEX, length, 402)
    result, count = withhold_logins(before + value)
    assert count == 1
    assert value not in result


@pytest.mark.parametrize(
    "text",
    [
        "auth at head " + _made_up(_HEX, 40, 501),
        "token rule, commit " + _made_up(_HEX, 40, 502),
        "https://example.org/key/blob/" + _made_up(_HEX, 40, 503),
        "keys.json sha256=" + _made_up(_HEX, 64, 504),
        "2,195 tokens in, 3,531 out, frozen " + _made_up(_HEX, 64, 505),
        "The token is gone. Look at " + _made_up(_HEX, 40, 506),
        "monkey and tokenizer " + _made_up(_HEX, 40, 507),
        "hotkey, turkey and keyword " + _made_up(_HEX, 40, 509),
        "2,195 inputtokens, frozen " + _made_up(_HEX, 64, 510),
        "The secretkey is gone. Look at " + _made_up(_HEX, 40, 511),
        "the secretkey rule, commit " + _made_up(_HEX, 40, 512),
        "mytokenvalue frozen " + _made_up(_HEX, 40, 513),
    ],
)
def test_records_digests_whole_named_commit_or_digest_stays(text: str) -> None:
    assert withhold_logins(text) == (text, 0)


def test_records_digests_whole_a_commit_word_does_not_free_a_64_digit_key() -> None:
    _, count = withhold_logins("the token at head " + _made_up(_HEX, 64, 508))
    assert count == 1
