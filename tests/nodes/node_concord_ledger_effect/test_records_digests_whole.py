# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Commits and digests are recorded whole; secrets stay withheld."""

from __future__ import annotations

import random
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
