# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Commits and digests are recorded whole; secrets stay withheld."""

from __future__ import annotations

import itertools
import random
import re
import string
from collections.abc import Callable

import pytest
from omnibase_infra.utils.util_dlq_credential_redaction import (
    CREDENTIAL_FIELD_NAME_FRAGMENTS,
)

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
    text = "token\nfrozen " + _made_up(_HEX, 40, 301)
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
        "token\n",
        "the dbpass\r\n\r\n",
        "The token is gone. Look at ",
        "The secretkey is gone. Look at ",
        "mytokenvalue frozen ",
        "the signing key (approx. 1) ",
        "the signing key (resp. Anna's) ",
        "the tokenizer ",
        "the pass-word is ",
        "pass_phrase ",
        "the to-ken is ",
    ],
)
def test_records_digests_whole_secret_named_in_the_sentence_is_withheld(
    before: str, length: int
) -> None:
    value = _made_up(_HEX, length, 402)
    result, count = withhold_logins(before + value)
    assert count == 1
    assert value not in result


#: The grid: an owner, how it is joined, the noun, its ending, what stands before the value, the value.
#: The version before digests were recorded whole withholds each of these values.
_OWNERS = ("", "my", "db", "root", "stripe", "encrypt", "priv", "x")
_NOUNS = (
    "key keys pass pw pwd password passwd passphrase secret token credential creds auth "
    "authorization bearer jwt hmac"
)
_TAILS = ("", "2", "value", "hash", "_id")
#: Owners that end in a digit, in a letter and in a hyphen: a number before a noun is a count only for tokens.
_NUMBERED = (
    "host7",
    "db1",
    "v2",
    "server 2",
    "2",
    "port 5432",
    "0.5",
    "a 1,234",
    "the db",
    "my-",
)
_JOINS = (" ", "_", "-", "")
_BEFORE = (
    *(" ", "=", ": ", " is ", "\n", "=\n", "` is `", " - ", " (approx. 1) "),
    *(" (resp. Anna's) ", ", e.g. ", ": see v2. ", " that we gave to Anna. It is "),
)
_SHAPES = (_made_up(_HEX, 40, 403), _made_up(_HEX, 64, 404), "A1" * 20, "b2C3" * 16)


def _secret_names() -> list[str]:
    names = [*CREDENTIAL_FIELD_NAME_FRAGMENTS]
    for noun in _NOUNS.split():
        for owner in _OWNERS:
            for tail in _TAILS:
                names += [owner + noun + tail, (owner + noun + tail).upper()]
                if owner:
                    names += [f"{owner}_{noun}{tail}", f"{owner}-{noun}{tail}"]
                    names += [owner + noun.capitalize() + tail]
        for owner, join, tail in itertools.product(_NUMBERED, _JOINS, ("", "s")):
            names += [owner + join + noun + tail, (owner + join + noun + tail).upper()]
    return names


def _recorded(withhold: Callable[[str], tuple[str, int]]) -> list[str]:
    """The cases of the grid whose value ``withhold`` lets through."""
    return [
        f"{name}{before}"
        for name, before, value in itertools.product(_secret_names(), _BEFORE, _SHAPES)
        if not name.lower().startswith("a 1,234 token")
        and value in withhold(f"the {name}{before}{value}")[0]
    ]


def test_records_digests_whole_no_secret_name_lets_its_value_through() -> None:
    assert _recorded(withhold_logins) == []


def test_records_digests_whole_the_grid_finds_one_name_that_gets_through() -> None:
    def leaky(text: str) -> tuple[str, int]:
        return (text, 0) if text.startswith("the dbpw ") else withhold_logins(text)

    assert set(_recorded(leaky)) == {"dbpw ", "dbpw - ", "dbpw (approx. 1) "} | {
        "dbpw (resp. Anna's) ",
        "dbpw is ",
        "dbpw that we gave to Anna. It is ",
    }


@pytest.mark.parametrize(
    "text",
    [
        "auth at head " + _made_up(_HEX, 40, 501),
        "token rule, commit " + _made_up(_HEX, 40, 502),
        "https://example.org/key/blob/" + _made_up(_HEX, 40, 503),
        "keys.json sha256=" + _made_up(_HEX, 64, 504),
        "2,195 tokens in, 3,531 out, frozen " + _made_up(_HEX, 64, 505),
        "The commit is gone. Look at " + _made_up(_HEX, 40, 506),
        "monkey, donkey and upward " + _made_up(_HEX, 40, 507),
        "hotkey, turkey and keyword " + _made_up(_HEX, 40, 509),
        "2,195 inputtokens, frozen " + _made_up(_HEX, 64, 510),
        "keyboard, bypass, passed and author " + _made_up(_HEX, 40, 511),
        "the secretkey rule, commit " + _made_up(_HEX, 40, 512),
        "the credit for a compass and a mickey " + _made_up(_HEX, 40, 513),
    ],
)
def test_records_digests_whole_named_commit_or_digest_stays(text: str) -> None:
    assert withhold_logins(text) == (text, 0)


@pytest.mark.parametrize(
    "before",
    [
        "the 2,195 tokens key ",
        "the key of 2,195 tokens ",
        "2195 tokens, frozen ",
        "h2,195 tokens ",
        "2,195 authtokens ",
        "2,19 tokens ",
    ],
)
def test_records_digests_whole_only_a_count_of_tokens_is_a_count(before: str) -> None:
    value = _made_up(_HEX, 64, 514)
    assert value not in withhold_logins(before + value)[0]


def test_records_digests_whole_a_commit_word_does_not_free_a_64_digit_key() -> None:
    _, count = withhold_logins("the token at head " + _made_up(_HEX, 64, 508))
    assert count == 1
