# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A secret given in ordinary words: "the door passcode is 482913" (OMN-26620).

A pattern list cannot catch every phrasing. This reads the common ones and leans
towards "sensitive": a wrong yes keeps a prompt with the caller, a wrong no
sends a secret to a model and writes it to disk. Naming a password without
giving one ("the password is required") is not sensitive.

All repetition is bounded: the gate runs on untrusted, possibly long input.
"""

from __future__ import annotations

import re

_FLAGS = re.IGNORECASE | re.ASCII

# Nouns whose value may be any word.
_WORD_NOUN = (
    r"password|passwd|pwd|pw|pass[ -]word|passcode|pass[ -]?phrase|client[ _-]secret"
    r"|(?:api|access|secret|private)[ _-]key|(?:wi-?fi|door|alarm|gate)[ _-]code"
)
# Nouns common in plain prose: only a value shaped like a secret counts.
_SHAPED_NOUN = (
    r"(?:signing|encryption|recovery|licen[sc]e)[ _-]key"
    r"|(?:access|auth|api|refresh)[ _-]?token|secret|token|key|credentials?|login"
)
_PIN_NOUN = r"pin(?:[ -]?(?:code|number))?"

_NOUN = re.compile(
    rf"\b(?:(?P<word>{_WORD_NOUN})|(?P<pin>{_PIN_NOUN})|(?P<shaped>{_SHAPED_NOUN}))\b",
    _FLAGS,
)
# "<noun> [for the office router] is [now set to] <value>"
_LINK = re.compile(
    r"(?:[ \t]{1,4}(?:for|of|to|on|in)(?:[ \t]{1,4}[\w'@.-]{1,30}){1,6}?)??"
    r"(?:'s\b|\s{1,4}(?:is|was|are|as|will\s{1,4}be|has\s{1,4}been)\b|\s{0,4}[:=])"
    r"(?:\s{0,4}[:=]|\s{1,4}(?:now|currently|still|just|actually|also|not|simply"
    r"|set|changed|reset|updated|to|be|going)\b){0,5}\s{0,4}",
    _FLAGS,
)
_QUOTED = re.compile(r"([\"'`])([^\"'`\n]{3,80})\1")
_TOKEN = re.compile(r"[^\s,;\"'`<>()\[\]{}]{1,200}")
_PIN_VALUE = re.compile(
    r"\d(?:[ -]?\d){2,11}(?!\w|\.\d)"
    r"(?!\s{0,3}(?:digits?|characters?|chars?|numbers?)\b)",
    _FLAGS,
)
_SYMBOLS = frozenset("!@#$%^&*+=~|?")

# "use <value> as the password"
_VALUE_AS = re.compile(
    r"(?<![^\s\"'`])(?P<value>[\"'`][^\"'`\n]{3,80}[\"'`]|[^\s,;\"'`]{1,200})"
    r"\s{1,4}as\s{1,4}(?:(?:the|a|an|your|my|our|their|its)\s{1,4})?"
    r"(?:(?:new|admin)\s{1,4})?(?P<noun>password|passcode|pass[ -]?phrase|secret|pin)\b",
    _FLAGS,
)
# "with the password <value>"
_WITH_NOUN = re.compile(
    r"\b(?:with|using|use|enter|type)\s{1,4}(?:(?:the|this|my|our)\s{1,4})?"
    r"(?:password|passcode|pass[ -]?phrase)\s{1,4}(?P<value>[^\s,;\"'`<>()]{1,200})",
    _FLAGS,
)
# "router password <value>", "admin / <value>": only a strong value counts
_BARE = re.compile(
    r"(?:\b(?:password|passcode|pwd)|\b(?:admin|root)\s{0,4}/)"
    r"\s{1,4}(?P<value>[^\s,;\"'`<>()]{6,200})",
    _FLAGS,
)
# "log in as admin with <value>", "the router login is admin / <value>"
_LOGIN_WITH = re.compile(
    r"\b(?:log(?:ged|s)?[ -]?in(?:to)?|sign(?:ed|s)?[ -]?in|ssh|connect(?:s|ed)?"
    r"|authenticate[sd]?|credentials?)\b[^.\n]{0,60}?"
    r"(?:\bwith\b|\s/)\s{0,4}(?P<value>[^\s,;\"'`<>()]{6,200})",
    _FLAGS,
)
# "username admin and password <value>"
_USER_AND_PASSWORD = re.compile(
    r"\b(?:user(?:[ -]?name)?|log[ -]?in\s{1,4}as|sign[ -]?in\s{1,4}as)\b"
    r"\s{0,4}[:=]?\s{1,4}(?:is\s{1,4})?[\w.@-]{1,64}"
    r"\s{0,4}(?:,|/|\band\b|\bwith\b)\s{0,4}(?:(?:the\s{1,4})?password)"
    r"\s{1,4}(?P<value>[^\s,;\"'`<>()]{1,200})",
    _FLAGS,
)

# Words that follow "the password is" without being one.
_NOT_A_VALUE = frozenset(
    """a about above after again all already also always an and any anything are as
    at available back bad be because been before behind below best blank both but by
    called can case change correct could current default different do does done due
    each either empty enough every expire field fine first for from gone good has
    have here hidden how if important in incorrect inside invalid it its key kept
    known last less long manager may might minimum missing more most much must my
    needed never new next no none not nothing now obvious of off ok old on one only
    optional or our out over own per policy private protected public reset right
    safe same secret secure sensitive sent set shared short should show shown so
    some something still strong such sure temporary than that the their them then
    there these they this those through to too under unique unknown unsafe up used
    valid very was weak were what when where which who why will with within without
    wrong yet you your read held sent built found made given taken written seen
    lost put got safer stronger weaker better worse longer shorter easier
    harder""".split()  # noqa: SIM905
)
_ORDINARY_ENDING = re.compile(r"(?:ed|ing|ly|able|ible|ive|ful|less|ion|ment|ity)$")
_NOT_A_LOGIN_VALUE = re.compile(r"(?:oauth|auth0|sha-?\d|ipv\d|2fa|mfa)|://", _FLAGS)
_CURLY_QUOTES = {0x2019: "'", 0x201C: '"', 0x201D: '"'}


def _shaped(value: str) -> bool:
    """Digits, symbols or a capital inside a word: not how prose is written."""
    return len(value) >= 4 and (
        any(c.isdigit() or c in _SYMBOLS for c in value)
        or re.search(r"[a-z][A-Z]", value) is not None
    )


def _word_value(value: str, *, passphrase: bool = False) -> bool:
    if _shaped(value):
        return True
    parts = [part for part in value.lower().split("-") if part]
    if len(value) < 4 or not all(part.isalpha() for part in parts):
        return False
    # "The passphrase is correct horse battery staple."
    if passphrase and parts == ["correct"]:
        return True
    return not all(
        part in _NOT_A_VALUE or _ORDINARY_ENDING.search(part) for part in parts
    )


def _login_value(value: str) -> bool:
    return (
        not _NOT_A_LOGIN_VALUE.search(value)
        and any(c.isalpha() for c in value)
        and (
            any(c in _SYMBOLS for c in value)
            or (
                any(c.isdigit() for c in value)
                and any(c.isupper() for c in value)
                and any(c.islower() for c in value)
            )
        )
    )


def _after_noun(text: str, noun: re.Match[str]) -> bool:
    link = _LINK.match(text, noun.end())
    if link is None:
        return False
    start = link.end()
    if noun["pin"]:
        return _PIN_VALUE.match(text, start) is not None
    quoted = _QUOTED.match(text, start)
    if quoted:
        return noun["word"] is not None or _shaped(quoted[2])
    token = _TOKEN.match(text, start)
    if token is None:
        return False
    value = token[0].rstrip(".:!?")
    if noun["word"]:
        return _word_value(value, passphrase="phrase" in noun[0].lower())
    # "user:123" or "env/prod:api" is the name of a key, not its value.
    if re.fullmatch(r"[a-z_.-]{1,60}[:/][\w*.-]{1,60}", value):
        return False
    return len(value) >= 6 and _shaped(value)


def states_a_secret(text: str) -> bool:
    """Whether ``text`` gives a password, passcode, PIN, secret or key in words."""
    # Tool inputs arrive JSON-encoded: an escaped newline is a space here.
    text = re.sub(r"\\[ntr]", " ", text).translate(_CURLY_QUOTES)
    if any(_after_noun(text, noun) for noun in _NOUN.finditer(text)):
        return True
    for found in _VALUE_AS.finditer(text):
        value = found["value"]
        if found["noun"].lower() == "pin":
            if _PIN_VALUE.fullmatch(value):
                return True
        elif value[0] in "\"'`" or _shaped(value.rstrip(".:!?")):
            return True
    if any(_shaped(m["value"].rstrip(".:!?")) for m in _WITH_NOUN.finditer(text)):
        return True
    if any(
        _login_value(m["value"].rstrip(".:"))
        for pattern in (_LOGIN_WITH, _BARE)
        for m in pattern.finditer(text)
    ):
        return True
    return any(
        _word_value(m["value"].rstrip(".:!?"))
        for m in _USER_AND_PASSWORD.finditer(text)
    )


__all__ = ["states_a_secret"]
