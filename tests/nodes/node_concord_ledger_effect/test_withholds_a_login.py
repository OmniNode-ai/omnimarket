# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A text holding something shaped like a login or key is recorded with that part withheld (OMN-28762).

Every value is made up and assembled at run time, so no file holds a key-shaped literal.
"""

from __future__ import annotations

import hashlib

import pytest

from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    withhold_logins,
)

pytestmark = pytest.mark.unit

_A = "aB3" * 14
_PEM = "-----BEGIN " + "PRIVATE KEY-----\n" + _A + "\n-----END " + "PRIVATE KEY-----"

# (text before, the withheld part, text after)
_HELD = {
    "github_token": ("use ", "gh" + "p_" + _A, " now"),
    "github_pat": ("use ", "github_" + "pat_" + _A, " now"),
    "slack": ("use ", "xo" + "xb-" + "1234567890-" + _A, " now"),
    "aws_access_key_id": ("use ", "AK" + "IA" + "ABCDEFGH12345678", " now"),
    "sk_key": ("use ", "s" + "k-" + _A, " now"),
    "jwt": ("use ", "ey" + "J" + _A + "." + _A + "." + _A, " now"),
    "private_key_block": ("key:\n", _PEM, "\nthanks"),
    "url_login": ("db postgres://", "admin:hunter2pw", "@db.example:5432/x"),
    "password_assignment": ("set password=", "hunter2pw", " and go"),
    "password_colon": ("Password: ", "hunter2pw", " then go"),
    "env_key": ("export MY_API_KEY=", "zz11yy22xx33", " done"),
    "quoted_json": ('{"client_secret": "', "zz11yy22xx33", '"}'),
    "authorization_header": ("Authorization: ", "Basic " + "dXNlcjpwYXNz", " end"),
    "bearer": ("send ", "Bearer " + _A, " end"),
    "password_flag": ("run it --password ", "hunter2pw", " please"),
    "user_flag": ("curl -u ", "admin:hunter2pw", " http://x.example"),
}


@pytest.mark.parametrize("case", sorted(_HELD))
def test_withholds_a_login(case: str) -> None:
    before, held, after = _HELD[case]

    text, count = withhold_logins(before + held + after)

    digest = hashlib.sha256(held.encode("utf-8")).hexdigest()
    marker = f"[withheld login or key: chars={len(held)} sha256={digest}]"
    assert text == before + marker + after
    assert count == 1


@pytest.mark.parametrize(
    "plain",
    [
        "",
        "the lane merged the change at 9:07 PM; see http://x.example/a:b",
        "token_count: 12 and secret_ref=lab/one",
        "mail a@b.example about the password rules",
        "git push -u origin main",
    ],
)
def test_withholds_a_login_leaves_plain_text_alone(plain: str) -> None:
    assert withhold_logins(plain) == (plain, 0)


def test_withholds_a_login_names_each_part() -> None:
    text, count = withhold_logins("password=one1111 then token=two22222 done")

    assert count == 2
    assert "one1111" not in text
    assert "two22222" not in text
    assert text.endswith(" done")
