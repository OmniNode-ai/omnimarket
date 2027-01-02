# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A text holding something shaped like a login or key is recorded with that part withheld (OMN-28762).

Every value is made up and assembled at run time, so no file holds a key-shaped literal.
"""

from __future__ import annotations

import hashlib
import random
import string
import time

import pytest

from omnimarket.handlers.prompt_screening.stated_secret import states_a_secret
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

# Short made-up values: no other rule reads them as random or as a known key.
_SHORT = "Zq" + "7mk"
_WORD = "sword" + "fish"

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
    "random_hex_64_said_to_be_a_key": ("the key ", _made_up(_HEX, 64, 11), " now"),
    "random_after_a_hash_word": (
        "look at ",
        _made_up(string.ascii_lowercase + string.digits, 40, 14),
        " now",
    ),
    "npm": ("use ", "np" + "m_" + "a1b2c3d4e5" * 3, " now"),
    "quoted_marks_only": ('password: "', "+-+-+-+-", '" ok'),
    "styled_label_and_a_mark_in_the_word": ("**password:** ", "ab*c3d", " ok"),
    "styled_label_and_a_code_span": ("**password:** `", "blue door 9", "` ok"),
    "styled_label_and_a_styled_value": ("**password:** **", _SHORT, "** ok"),
    "pw_name": ("set pw=", _SHORT, " and go"),
    "pwd_name": ("pwd: ", _SHORT, " then"),
    "pass_name_env": ("export PASS=", _SHORT, " done"),
    "pass_name_colon": ("then pass: ", _SHORT, " and go"),
    "pass_name_colon_word_at_line_end": ("pass: ", _WORD, ""),
    "pass_name_attached_colon": ("openssl -passin pass:", _SHORT, " -in x"),
    "pass_name_json": ('{"pass": "', _SHORT, '"}'),
    "pass_name_owned": ("DB_PASS=", _SHORT, " run"),
    "pass_name_camel": ("smtpPass: ", _SHORT, " ok"),
    "pass_name_dotted": ("mail.smtp.pass=", _SHORT, " ok"),
    "pw_flag": ("run --pw ", _SHORT, " please"),
    "pass_flag": ("run --pass ", _SHORT, " please"),
    "owned_pass_like_a_pull_request": ("db_pass: ", "ab#12", " and go"),
    "pass_that_only_starts_like_a_pull_request": ("pass: ", "ab#12cd", " and go"),
    "pass_with_a_capital_and_a_number": ("pass: ", "Summer#2026", " and go"),
    "sshpass_environment": ("SSHPASS=", _SHORT, " sshpass -e ssh target"),
    "pwd_that_is_no_directory": ("PWD=", _SHORT, " ok"),
    "mysql_attached": ("mysql -u root -p", _SHORT, " shop"),
    "mysql_quoted": ("mysql -h db -p'", "ab 12 cd", "' shop"),
    "mysqldump": ("mysqldump --single-transaction -p", _SHORT, " shop > x.sql"),
    "mariadb": ("mariadb -u root -p", _SHORT, " shop"),
    "mysql_continued_line": ("mysql -u root \\\n  -p", _SHORT, " shop"),
    "sshpass": ("sshpass -p ", _SHORT, " ssh target"),
    "sshpass_attached": ("sshpass -p", _SHORT, " ssh target"),
    "sshpass_joined_options": ("sshpass -vp ", _SHORT, " ssh target"),
    "sshpass_quoted": ('sshpass -p "', "ab 12", '" ssh target'),
    "sshpass_after_its_options": (
        "sshpass -v -P word: -p ",
        _SHORT,
        " ssh target",
    ),
    "sshpass_continued_line": ("sshpass -p \\\n  ", _SHORT, " ssh target"),
    "prose": ("the password is ", _SHORT, " for now"),
    "prose_word": ("the password is ", _WORD, " today"),
    "prose_full_stop": ("the password for the box is ", _SHORT, "."),
    "prose_set_to": ("I changed the password to ", _SHORT, " today"),
    "prose_value_first": ("use ", _SHORT, " as the password"),
    "prose_with_the_password": ("log in with the password ", _WORD, " now"),
    "prose_pw": ("the pw is ", _SHORT, " ok"),
    "prose_pin": ("the pin is ", "482913", " ok"),
    "prose_number": ("the password is ", "482913", " ok"),
    "prose_passcode_quoted": ('the passcode is "', "blue door 9", '" ok'),
    "prose_login_with": ("log in as admin with ", _SHORT + "!x", " now"),
    "prose_user_and_password": ("username admin and password ", _WORD, " for it"),
    "prose_bare": ("router password ", _SHORT + "!x", " ok"),
    "prose_value_first_pin": ("use ", "482913", " as the pin"),
    "prose_value_first_quoted": ("use ", '"blue door"', " as the password"),
    "prose_with_full_stop": ("log in with the password ", _WORD, "."),
    "prose_value_with_a_slash": ("the password is ", "/" + _SHORT, " ok"),
    "prose_curly_apostrophe": ("the password\u2019s ", _SHORT, " ok"),
    "prose_before_an_escaped_newline": ("the password is\\n", _SHORT, " ok"),
    "prose_in_escaped_json": (
        '{\\"note\\": \\"the password is ',
        _WORD,
        '\\"}',
    ),
    "bold_label_colon_inside": ("**Password:** ", _SHORT, " ok"),
    "bold_label_colon_outside": ("**Password**: ", _WORD, " ok"),
    "bold_label_and_value": ("**Password**: **", _SHORT, "** ok"),
    "bold_italic_label": ("***Password:*** ", _SHORT, " ok"),
    "italic_label": ("*Password*: ", _SHORT, " ok"),
    "underscore_bold_label": ("__Password__: ", _SHORT, " ok"),
    "struck_label": ("~~Password~~: ", _SHORT, " ok"),
    "html_bold_label": ("<b>Password:</b> ", _SHORT, " ok"),
    "code_label": ("`password`: ", _WORD, " ok"),
    "code_label_colon_inside": ("`Password:` ", _SHORT, " ok"),
    "code_value_under_bold_label": ("**Password:** `", _SHORT, "` ok"),
    "code_owned_name": ("`DB_PASS`: ", _SHORT, " ok"),
    "bold_short_name": ("**PW:** ", _SHORT, " ok"),
    "bold_label_in_words": ("**DB password** is ", _SHORT, " ok"),
    "code_label_in_words": ("the `password` is ", _WORD, " today"),
    "bullet_bold_label": ("- **Password**: ", _SHORT, ""),
    "bullet_label_dash": ("- Password - ", _WORD, ""),
    "bullet_bold_label_dash": ("* **Password** \u2013 ", _SHORT, "\nnext"),
    "bold_label_dash": ("**Password** - ", _SHORT, ""),
    "bold_label_value_on_next_line": ("**Password:**\n`", _SHORT, "`"),
    "label_value_on_a_bullet": ("Password:\n- ", _SHORT, ""),
    "bold_label_value_on_a_bullet": ("**Password:**\n\u2022 ", _WORD, ""),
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
        f"head {_SHA} on base: {_SHA}, merged {_SHA} as commit {_SHA}",
        f"see owner/repo#9704 head {_SHA} and owner/repo base {_SHA}",
        f"digest sha256:{_made_up(_HEX, 64, 13)} of the image",
        "run 5b0f2a44-1f0e-4a4e-9d7a-3b1c8a2f6e11 finished",
        "in src/omnimarket/nodes/node_concord_ledger_effect/handlers/x.py",
        "HandlerWorkLedgerAppendEffectProtocolAdapter and ROLLING_WORK_LEDGER_EXPORT",
        "test_withholds_a_login_leaves_plain_text_alone_for_OMN28762",
        "report q-concord28762b-2335-r2-2026-12-30T0611Z.md",
        "image 20261229T114007Z-d8e0a5c1b9f2 is back",
        "max_tokens: 4096 and input_tokens=12",
        "read it from secret://lab/one",
        "a" * 40 + " " + "7" * 40,
        "record 01HZX4K7Q9M2N8P5R3T6V1W4Y7 of the run",
        "branch q-a1-b2-c3-d4-e5-f6-g7-h8-i9-j0-k1-l2-m3",
        "Ab----------------------------Cd",
        "PWD=/srv/work/tree and OLDPWD=/opt/work",
        "PWD=/srv/work/OMN-28762/tree and OLDPWD=/opt/work2/x",
        "bypass=true, first_pass=true, compass: north",
        "all tests pass and the second pass is done",
        "DUPLICATE PASS: omnimarket#9704 is open",
        "run mysql -u root -p and type it at the prompt",
        "mysql -h db -P 3306 -e 'select 1'",
        "sshpass is not installed; ssh -p 22 agent@db.example",
        "sshpass -e ssh -p 22 agent@db.example",
        "mysql --port=3306 -e 'select 1'",
        "the mysql-proxy is up; use ssh -p2222 host",
        "the password is required and the password was changed by the owner",
        "the password is stored in the secret store",
        "use the password manager",
        "the key is OMN-28762 and the token is read from the store",
        "the pin is missing",
        "the **password** is required and `password` rules apply",
        "- Password - reset flow for the owner",
        "all tests **pass** - done",
        "**Note:** the gate passed",
        "**bold** words, `code_name` and __init__.py stay",
        "run `git log` then **stop**",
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


def test_withholds_a_login_to_the_end_of_the_line_that_ends_a_key_block() -> None:
    text, count = withhold_logins(f"see {_PEM}left-over\nafter")

    assert count == 1
    assert "left-over" not in text
    assert text.endswith("\nafter")


def test_withholds_a_login_reading_a_long_word_once() -> None:
    """Time in step with the length of the text: a name is looked for from the start of a word only."""
    text = "a" * 200_000
    started = time.monotonic()

    assert withhold_logins(text) == (text, 0)
    assert time.monotonic() - started < 10


@pytest.mark.parametrize(
    "text",
    [
        "sshpass -d " * 20_000,
        "_1" * 50_000 + "x=1",
        "mysql -e " * 20_000,
    ],
    ids=["many_commands", "long_name", "many_clients"],
)
def test_withholds_a_login_in_bounded_time(text: str) -> None:
    started = time.monotonic()

    assert withhold_logins(text)[1] == 0
    assert time.monotonic() - started < 10


def test_withholds_a_login_the_gate_reads_as_before() -> None:
    """A plain word after "with the password" is withheld here; the gate's answer is unchanged."""
    text = "log in with the password " + _WORD + " now"

    assert withhold_logins(text)[1] == 1
    assert states_a_secret(text) is False
