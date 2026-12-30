# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A secret given to a name (``OPENAI_API_KEY=…``, ``--token …``), in a command, or inside
a web address (OMN-26620 AC104).

The name decides whether the value may be a secret, and the value decides whether it is
one or only points to one (``$MY_KEY``, ``os.environ[…]``, ``<your key>``, a path).
A wrong yes keeps a prompt with Claude, a wrong no sends a secret to a model: where
both are possible, this says yes. Every repetition is bounded, for a prompt may be long.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Iterator
from functools import lru_cache

from omnimarket.handlers.prompt_screening.stated_secret import tells_how_it_is_kept

#: A name, then ``=``, ``:``, ``:=`` or ``=>``. The name is bounded and never given back.
_NAMED = re.compile(
    r"(?a)(?<!\w)([A-Za-z_][\w-]{0,79}+)\\?[\"']?\]?([ \t]{0,8}(?::=|=>|[=:])[ \t]{0,8})"
)
#: The type between a name and its value: ``api_key: str | None = "…"``.
_TYPE = re.compile(r"(?a)[A-Za-z_][\w.\[\]|, \t]{0,60}?[ \t]{0,4}=[ \t]{0,8}(?=[\"'`])")
#: The value on the same line, also as the first of a list. It is only looked at, so a
#: name inside a value is seen too.
_VALUE = re.compile(
    r"(?a)(?:[\[(][ \t]{0,4}(?=[\"'`]))?[A-Za-z]{0,2}\\?([\"'`])([^\"'`\n]{1,160})"
    r"|([^\s\"'`,;]{1,160})"
)
#: The value alone on the line after its name.
_NEXT_LINE = re.compile(
    r"(?a)\r?\n[ \t]{0,20}([^\s\"'`,;]{16,160})[ \t]{0,20}(?=\r?\n|$)"
)

_QUOTE = r"[\"']?"
_GIVEN = r"([^\s\"'`]{1,160})"
#: Commands and data that give a value to a name in another way: a flag (its value may
#: stand on the next line), ``setx``, ``gh secret set``, and a ``name``/``value`` pair.
_NAME_THEN_VALUE = tuple(
    re.compile("(?ai)" + pattern)
    for pattern in (
        rf"(?<![\w-])--([a-z][\w-]{{0,79}}+)(?:=|(?:\s|\\(?=\r?\n)){{1,12}}){_QUOTE}(?!-){_GIVEN}",
        rf"\bsetx\s{{1,4}}{_QUOTE}([a-z_]\w{{0,79}}){_QUOTE}\s{{1,4}}{_QUOTE}{_GIVEN}",
        rf"\bdefine\(\s{{0,4}}{_QUOTE}([a-z_]\w{{0,79}}){_QUOTE}\s{{0,4}},\s{{0,4}}{_QUOTE}{_GIVEN}",
        r"<([a-z_][\w-]{0,60}(?:password|passwd|pwd)|password|passwd|pwd)>\s{0,20}([^\s<]{1,160})\s{0,20}</",
        rf"\bconfigure\s{{1,4}}set\s{{1,4}}([a-z_][\w.]{{0,79}})\s{{1,4}}{_QUOTE}{_GIVEN}",
        # A Dockerfile: "ENV NAME value"
        rf"(?m:^)[ \t]{{0,8}}(?-i:ENV|ARG)[ \t]{{1,4}}([a-z_]\w{{0,79}})[ \t]{{1,4}}{_QUOTE}{_GIVEN}",
        # fish: "set -gx NAME value"
        rf"\bset\s{{1,4}}-[a-z]{{1,4}}\s{{1,4}}([a-z_]\w{{0,79}})\s{{1,4}}{_QUOTE}{_GIVEN}",
        rf"\bsecret\s{{1,4}}set\s{{1,4}}([a-z_][\w-]{{0,79}})\s[^\n]{{0,120}}?(?:--body|-b)[= ]{_QUOTE}{_GIVEN}",
        rf"\bname{_QUOTE}\s{{0,4}}[:=]\s{{0,4}}{_QUOTE}([a-z_][\w-]{{0,79}}){_QUOTE}[\s,]{{1,40}}"
        rf"{_QUOTE}value{_QUOTE}\s{{0,4}}[:=]\s{{0,4}}{_QUOTE}{_GIVEN}",
    )
)
#: The same where words may stand as well, so the value has to look like one:
#: ``getenv("NAME", "…")``, ``<name>…</name>``.
_NAME_THEN_TEXT = tuple(
    re.compile("(?a)" + pattern)
    for pattern in (
        r"[\"']([A-Za-z_][\w-]{0,79})[\"']\s{0,4},\s{0,4}[\"']([^\"'\n]{1,160})[\"']",
        r"<([A-Za-z_][\w-]{0,79})>\s{0,20}([^\s<]{1,160})\s{0,20}</",
    )
)
#: The value for the case that the name has none: ``process.env.NAME || "…"``.
_FALLBACK = re.compile(
    r"(?a)(?<!\w)([A-Za-z_]\w{0,79}+)[\"'\])]{0,4}\s{0,4}(?:\|\||\?\?|\bor\b)"
    r"\s{0,4}[\"'`]([^\"'`\n]{1,160})[\"'`]"
)
#: Ordinary sentences: "here is my key …", "use this token …", "use … as the api key".
_MINE = re.compile(
    r"(?ai)\b(?:my|our|this|the|wi-?fi)\s{1,4}(?:[a-z-]{1,20}\s{1,4}){0,2}?"
    r"(key|token|secret|pass|password|passcode|passphrase)\b"
    r"(?:\s{1,4}(?:is|was)\b|\s{0,4}[:=,-])?\s{1,4}[\"'`]?([^\s\"'`,;]{6,160})"
)
_AS_THE_KEY = re.compile(
    r"(?ai)(?<![^\s\"'`])([^\s\"'`,;]{16,160})[\"'`]?\s{1,4}(?:as|for|is)\s{1,4}(?:the|my|our|your)\s{1,4}"
    r"(?:[a-z-]{1,20}\s{1,4}){0,2}?(?:key|token|secret|password)\b"
)
#: What a browser proves a sign-in with.
_COOKIE = re.compile(
    r"(?ai)(?:\bcookie[\"']?\s{0,4}[:=,]|\bcurl\b[^\n]{0,300}?\s(?:-b|--cookie))([^\n]{1,2000})"
)
_COOKIE_VALUE = re.compile(r"=([^\s;\"'=]{16,512})")
#: The words, and then the key: ``| API key | … |``, ``Authorization: token …``.
_WORDS_THEN_KEY = re.compile(
    r"(?ai)\b(?:(?:api|access|secret|private|auth)[ _-]?(?:key|token)"
    r"|authorization[\"']?\s{0,4}[:=,]\s{0,4}[\"'`]?[a-z]{1,20})"
    r"[ \t|:`\"'=-]{1,12}([\w+/.=-]{16,160})"
)
#: Text that gives a password without a name of its own: SQL, ``.netrc``.
_PASSWORD_GIVEN = tuple(
    re.compile("(?ai)" + pattern)
    for pattern in (
        r"\b(?:identified\s{1,4}by|(?:with|encrypted|login|set)\s{1,4}password)(?:\s{0,4}=)?\s{0,4}'([^'\n]{3,128})'",
        r"\b(?:docker|podman|az|oc|helm|skopeo|buildah)\s[^\n]{0,60}?\blogin\b(?:[^\n\\]|\\\r?\n){0,200}?\s-p[ =]?[\"']?([^\s\"']{3,512})",
        r"\b(?:echo|printf)\s{1,4}(?:-n\s{1,4}|[\"']?%s(?:\\n)?[\"']?\s{1,4})?[\"']?([^\s\"'|]{3,512})[\"']?\s{0,4}\|[^\n|]{0,200}--password-stdin",
        r"--password-stdin\s{0,4}<<<\s{0,4}[\"']?([^\s\"']{3,512})",
        r"\bmysql(?:dump|admin)?\s[^\n]{0,200}?(?<=\s)-p(\S{3,128})",
        r"\b(?:redis-cli\s[^\n]{0,200}?(?<=\s)-a|sshpass\s{1,4}-p)\s{0,4}[\"']?([^\s\"']{3,128})",
        r"\bmachine\s{1,8}\S{1,128}\s{1,8}login\s{1,8}\S{1,128}\s{1,8}password\s{1,8}(\S{3,128})",
    )
)
#: A person and a password with a colon between: in a web address, and for ``curl -u``.
_PERSON_AND_PASSWORD = tuple(
    re.compile("(?a)" + pattern)
    for pattern in (
        r"://([^\s/:@\"']{0,256}):([^\s/\"']{3,512})@[\w\[]",
        rf"\bcurl\b[^\n]{{0,300}}?\s(?:-u|--user)[ =]?\s{{0,4}}{_QUOTE}([^\s:\"']{{1,64}}):([^\s\"']{{3,160}})",
    )
)
_BASIC = re.compile(
    r"(?ai)\bauthorization[\"']?\s{0,4}[:=,]\s{0,4}[\"'`]?basic\s{1,4}([a-z0-9+/]{8,512}={0,2})"
)

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
#: What may stand behind the name of a secret: ``_2``, ``_PROD``, ``_data``.
_BEHIND = re.compile(
    r"(?:_(?:\d{1,3}|prod|production|dev|staging|test|old|new|live|main|backup|value"
    r"|data|raw|base|base64|b64))+$"
)
#: Whose "pass" is a password.
PASS_OWNERS = (
    "db|database|user|admin|root|my|mysql|pg|postgres|smtp|imap|ftp|mail"
    "|email|sudo|ssh|redis|mongo|login|auth|app|http|proxy|api|web"
)
_SECRET_NAME = re.compile(
    r"(?:^|_)(?:secret|secret_?key|access_?key|private_?key|auth_?key|token|passcode"
    r"|pwd|credentials?)$|(?:api_?key|password|passwd|passphrase)$"
    # "first_pass" is a result, "db_pass" is a password.
    rf"|(?:^|(?:^|_)(?:{PASS_OWNERS})_)pass$"
)
_KEY_NAME = re.compile(r"(?:^|_)key$")
_NAMES_NO_SECRET = re.compile(
    r"(?:^|_)(?:(?:primary|foreign|cache|sort|partition|public|dict|index|group)_key"
    r"|(?:page|csrf)_token)$"
)
_PASSWORD_NAME = re.compile(r"(?:pass|password|passwd|passphrase|passcode|pwd)$")

#: Text that points to a value: a variable, a template, code that reads it.
_REFERENCE = re.compile(
    r"\$(?:\w+$|[{(])|%\w+%|[<{(\[]|(?:os|process|env|environ|import\.meta)\.|getenv\b",
    re.I,
)
_CALL = re.compile(r"(?a)[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*[(\[]")
_CODE_NAME = re.compile(r"(?a)[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*[)\]}]*")
#: ``~/.ssh/id_rsa``, ``/srv/app/key.pem``, ``backups/2024-12/orders.sql.gz``.
_PATH = re.compile(
    r"(?a)(?:~|\.{1,2}|[A-Za-z]:)?[/\\][\w.@ -]{1,60}(?:[/\\][\w.@ -]{1,60}){1,12}[/\\]?"
    r"|(?:~|\.{1,2})/[\w.@ -]{1,80}"
    r"|[\w.@-]{1,60}(?:/[\w.@-]{1,60}){1,12}\.[A-Za-z]{2,5}"
)
#: Words and numbers that only label something: ``invoice-row-2024-001``.
_LABEL = re.compile(r"(?a)(?:[A-Za-z]+|\d+)(?:[-_./: ](?:[A-Za-z]+|\d+))+")
#: A value that is itself the name of a field: ``"password": "new_password"``.
_NAMES_A_FIELD = re.compile(
    r"(?ai)[a-z]+(?:[-_ ][a-z]+)*[-_ ]"
    r"(?:key|secret|token|password|passwd|credentials?|field|name|header|column|param)"
)
#: Text that only stands for a value. A word like "secret" counts only when it is
#: all there is, and "your"/"example" only without a digit: people do choose such passwords.
#: Asked in separate steps (see ``_stands_for``): as one pattern it backtracked through
#: every value, which made a long run of assignments slow.
_ONLY_THAT = re.compile(
    r"(?:(.)\1*|none|null|true|false|password|passwd|pass"
    r"|secret|token|string|same-origin|include|omit)",
    re.I,
)
_FILLER = re.compile(r"your|example|placeholder|dummy|redacted|change_?me", re.I)
_DIGIT = re.compile(r"\d")
#: What a shortened or masked value ends with.
_CUT_OFF = ("...", "\u2026", "***")
_SHORTEST = 6
_LONG = 16
#: Texts about a password that stand where its value would: rules for a form, the kind of
#: a word, the address of a page, a sentence for people.
_RULE = (
    r"(?:required\w*|exclude\w*|prohibit\w*|missing\w*|present\w*|accepted\w*|nullable|optional"
    r"|sometimes|bail|filled|confirmed|hashed|encrypted|hidden|text|string|email|number"
    r"|boolean|object|array|min|max|size|between|same|different|current_password|regex"
    r"|not_regex|alpha\w*|ascii|uncompromised|letters|numbers|symbols|mixed\w*|in|not_in)"
    r"(?::[^|\n]{0,80})?"
)
_WORDS_ABOUT_IT = re.compile(
    rf"(?ai){_RULE}(?:\|{_RULE}){{0,12}}"
    r"|/[a-z]+(?:[-_/][a-z]+)*/?(?:\?[\w=&-]{0,80})?"
    r"|(?=.*\s)(?=.*(?:pass|token|key|secret|code|kennwort))\D*"
    r"|(?=.*\s)\D*\?"
)
#: "reset_password" is a thing to do, "db_password" holds one.
_SOMETHING_TO_DO = re.compile(
    r"^(?:forgot(?:ten)?|reset|change|update|show|hide|toggle|confirm|verify|validate"
    r"|check|is|has|use|enter|set|get|create|generate|refresh|revoke|parse|next)_"
)


def _stands_for(text: str) -> bool:
    if _ONLY_THAT.fullmatch(text):
        return True
    if "\n" not in text and (text.endswith(_CUT_OFF) or text[-4:].lower() == "xxxx"):
        return True
    return bool(_FILLER.search(text)) and not _DIGIT.search(text)


def _is_value(text: str, shortest: int = _SHORTEST) -> bool:
    return (
        len(text) >= shortest
        and not _REFERENCE.match(text)
        and not _stands_for(text)
        and not _PATH.fullmatch(text)
    )


def _mixed(text: str) -> bool:
    # Each distinct character once: a long run of assignments asks this thousands of
    # times, and a scan of every character cost more than the patterns did.
    seen = set(text)
    return any(c.isdigit() for c in seen) and any(c.isalpha() for c in seen)


@lru_cache(maxsize=256)
def plain_name(name: str) -> tuple[str, bool]:
    """The name in one spelling, without what stands behind it, and whether it is plural."""
    plain = _CAMEL.sub("_", name).replace("-", "_").lower()
    plain = _BEHIND.sub("", plain)
    several = plain.endswith(("keys", "tokens", "secrets", "passwords"))
    return (plain[:-1] if several else plain), several


@lru_cache(maxsize=256)
def _may_hold_one(plain: str) -> bool:
    return bool(
        _SECRET_NAME.search(plain) or _KEY_NAME.search(plain)
    ) and not _NAMES_NO_SECRET.search(plain)


def _looks_random(text: str) -> bool:
    return len(text) >= _LONG and _mixed(text) and not _LABEL.fullmatch(text)


def _named(name: str, text: str, *, quoted: bool, given: bool) -> bool:
    """Whether ``text`` is the secret of ``name``. ``given`` says that nothing but a value
    can stand there: an environment line, a flag, a command."""
    plain, several = plain_name(name)
    if not _may_hold_one(plain) or not _is_value(text):
        return False
    if not quoted and _CALL.match(text):
        return False
    if several or not _SECRET_NAME.search(plain):
        return _looks_random(text) and (quoted or not _dotted(text))
    if _NAMES_A_FIELD.fullmatch(text):
        return False
    if quoted and (
        _WORDS_ABOUT_IT.fullmatch(text)
        or (
            not _mixed(text)
            and (
                _SOMETHING_TO_DO.match(plain)
                # A password may be one plain word, a token never is.
                or (
                    len(text) < _LONG
                    and text.isalpha()
                    and not _PASSWORD_NAME.search(plain)
                )
            )
        )
    ):
        return False
    if quoted or given:
        return True
    if _CODE_NAME.fullmatch(text) and not _mixed(text):
        return False
    return _mixed(text) and (len(text) >= _LONG or bool(_PASSWORD_NAME.search(plain)))


def _dotted(text: str) -> bool:
    """``settings.client_key``: every part is a word of code, not a piece of a key."""
    parts = text.split(".")
    return len(parts) > 1 and all(re.fullmatch(r"(?a)[a-z_]+\d{0,2}", p) for p in parts)


def _in_assignments(text: str) -> Iterator[bool]:
    for found in _NAMED.finditer(text):
        name, sign = found.groups()
        if not _may_hold_one(plain_name(name)[0]):
            continue
        start = found.end()
        if ":" in sign and (typed := _TYPE.match(text, start)):
            start = typed.end()
        value = _VALUE.match(text, start)
        if value is None:
            if below := _NEXT_LINE.match(text, start):
                yield _looks_random(below[1]) and _named(
                    name, below[1], quoted=False, given=False
                )
            continue
        quote, inside, bare = value.groups()
        upper = name.isupper() and (
            not sign.strip("=:")
            or (":" in sign and not _CODE_WORD.fullmatch(bare or ""))
        )
        yield _named(
            name,
            inside if quote else bare.rstrip(").}]"),
            quoted=bool(quote),
            given=upper,
        )


#: Types and settings that stand behind an upper-case name in code.
_CODE_WORD = re.compile(
    r"(?a)(?:str|int|bool|bytes|float|String|Secret\w*|Optional\S*|[a-z_]+\.\S*)"
)
#: Words after ``--password`` in a sentence about the flag.
_ABOUT_A_FLAG = re.compile(
    r"(?i)(?:option|argument|param\w*|instead|prompts?|flags?|stands?|should|value)\W*"
)


def _in_commands(text: str) -> Iterator[bool]:
    for pattern in _NAME_THEN_VALUE:
        for name, value in pattern.findall(text):
            if not _ABOUT_A_FLAG.fullmatch(value):
                yield _named(name, value, quoted=False, given=True)
    for pattern in _NAME_THEN_TEXT:
        for name, value in pattern.findall(text):
            yield _named(name, value, quoted=False, given=False)
    for name, value in _FALLBACK.findall(text):
        yield _named(name, value, quoted=True, given=False)
    for noun, value in _MINE.findall(text):
        value = value.rstrip(".:!?)")
        shortest = _LONG if noun.lower() in ("key", "token", "secret") else 8
        yield (
            len(value) >= shortest
            and _is_value(value)
            and _mixed(value)
            and not tells_how_it_is_kept(value)
            and (shortest < _LONG or _many_digits(value))
            and not _LABEL.fullmatch(value)
            and not _WORDS_OF_CODE.fullmatch(value)
        )
    for value in _AS_THE_KEY.findall(text):
        yield (
            _is_value(value)
            and _looks_random(value)
            and _many_digits(value)
            and not _WORDS_OF_CODE.fullmatch(value)
        )
    for cookies in _COOKIE.findall(text):
        for value in _COOKIE_VALUE.findall(cookies):
            yield _is_value(value) and _looks_random(value)
    for value in _WORDS_THEN_KEY.findall(text):
        yield _is_value(value) and _looks_random(value)
    for pattern in _PASSWORD_GIVEN:
        for value in pattern.findall(text):
            yield _is_value(value, 3)
    for pattern in _PERSON_AND_PASSWORD:
        for person, value in pattern.findall(text):
            yield value != person and _is_value(value, 3)
    for value in _BASIC.findall(text):
        yield _is_person_and_password(value)


#: ``customer_id_2024``, ``pbkdf2_sha256``: names, though digits stand in them.
_WORDS_OF_CODE = re.compile(
    r"(?a)[a-z]+\d{0,4}(?:[_.-](?:[a-z]+\d{0,4}|\d{1,4})){1,8}(?:\(\S*)?"
)


def _many_digits(text: str) -> bool:
    """A key has several, the name of a class (``OAuth2Code``) has one."""
    return sum(c.isdigit() for c in text) > 2


def _is_person_and_password(value: str) -> bool:
    try:
        return b":" in base64.b64decode(value + "=" * (-len(value) % 4), validate=True)
    except (binascii.Error, ValueError):
        return False


def gives_a_named_secret(text: str) -> bool:
    """Whether ``text`` gives a secret's own value to a name, a command or an address."""
    return any(_in_assignments(text)) or any(_in_commands(text))


__all__ = ["PASS_OWNERS", "gives_a_named_secret", "plain_name"]
