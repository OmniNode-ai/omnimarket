# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A text holding something shaped like a login or key is recorded with that part withheld (OMN-28762).

Every value is made up and assembled at run time, so no file holds a key-shaped literal.
"""

from __future__ import annotations

import hashlib
import random
import string

import pytest

from omnimarket.nodes.node_concord_ledger_effect.handlers import (
    handler_concord_ledger,
)
from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    withhold_logins,
)

pytestmark = pytest.mark.unit

_A = "aB3" * 14
_PEM = "-----BEGIN " + "PRIVATE KEY-----\n" + _A + "\n-----END " + "PRIVATE KEY-----"

_HEX = "0123456789abcdef"
_ALNUM = string.ascii_letters + string.digits


def _made_up(alphabet: str, length: int, seed: int) -> str:
    """A random string of no known shape, the same on every run."""
    draw = random.Random(seed)
    return "".join(draw.choice(alphabet) for _ in range(length))


_SHA = _made_up(_HEX, 40, 1)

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
    "compact_json": ('{"user":"a","password":"', "hunter2pw", '"}'),
    "compact_quoted_dict": ("{'api_key':'", "zz11yy22xx33", "'}"),
    "escaped_json": ('{\\"password\\":', '\\"hunter2pw\\"', " }"),
    "name_colon_value": ("use password:", "hunter2pw", " now"),
    "after_a_label": ("Note: password=", "hunter2pw", " and go"),
    "url_token_user": ("clone https://", _made_up(_ALNUM, 20, 2), "@git.example/r"),
    "url_password_only": ("redis://", ":hunter2pw", "@cache.example:6379"),
    "url_password_with_at": ("db postgres://", "admin:hun@ter2pw", "@db.example/x"),
    "linear_key": ("use ", "lin_" + "api_" + _made_up(_ALNUM, 40, 3), " now"),
    "hugging_face": ("use ", "h" + "f_" + _made_up(_ALNUM, 34, 4), " now"),
    "gitlab": ("use ", "gl" + "pat-" + _made_up(_ALNUM, 20, 5), " now"),
    "named_flag": ("run --client-secret ", "hunter2pw", " please"),
    "random_alnum": ("use ", _made_up(_ALNUM, 32, 6), " now"),
    "random_base64": ("use ", _made_up(_ALNUM + "+/", 40, 7), " now"),
    "random_url_safe": ("use ", _made_up(_ALNUM + "-_", 43, 8), " now"),
    "random_lower": (
        "use ",
        _made_up(string.ascii_lowercase + string.digits, 40, 9),
        " now",
    ),
    "random_hex_32": ("the value is ", _made_up(_HEX, 32, 10), " ok"),
    "random_hex_64": ("use ", _made_up(_HEX, 64, 11), " now"),
    "random_hex_after_a_word_that_ends_in_at": (
        "that ",
        _made_up(_HEX, 40, 12),
        " ok",
    ),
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
        "clone ssh://git@git.example/r and open http://x.example:8080/path",
        f"head {_SHA} on base: {_SHA}, merged {_SHA} at {_SHA}",
        f"see owner/repo#9704 {_SHA} and owner/repo@{_SHA}",
        f"digest sha256:{_made_up(_HEX, 64, 13)} of the image",
        "run 5b0f2a44-1f0e-4a4e-9d7a-3b1c8a2f6e11 finished",
        "in src/omnimarket/nodes/node_concord_ledger_effect/handlers/x.py",
        "HandlerWorkLedgerAppendEffectProtocolAdapter and ROLLING_WORK_LEDGER_EXPORT",
        "test_withholds_a_login_leaves_plain_text_alone_for_OMN28762",
        "report q-concord28762b-2335-r2-2026-12-30T0611Z.md",
        "image 20261229T114007Z-d80ee505 is back",
        "a" * 40 + " " + "7" * 40,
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


def test_withholds_a_login_from_many_key_openers_with_one_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long text of openers is one block: its end is looked for once, not once an opener."""
    searches: list[int] = []
    end = handler_concord_ledger._PEM_END

    class _Counted:
        def search(self, text: str, start: int) -> object:
            searches.append(start)
            return end.search(text, start)

    monkeypatch.setattr(handler_concord_ledger, "_PEM_END", _Counted())
    openers = ("-----BEGIN " + "PRIVATE KEY-----\n") * 500

    text, count = withhold_logins("see " + openers)

    assert (count, len(searches)) == (1, 1)
    assert "PRIVATE KEY-----" not in text


def test_withholds_a_login_in_each_of_two_key_blocks() -> None:
    two_lines = withhold_logins(f"{_PEM}\nbetween\n{_PEM}\nafter")
    one_line = withhold_logins(f"{_PEM} between {_PEM}\nafter")

    assert two_lines[1] == 2
    assert "\nbetween\n" in two_lines[0]
    for text, _count in (two_lines, one_line):
        assert "PRIVATE KEY" not in text
        assert _A not in text
        assert text.endswith("\nafter")
