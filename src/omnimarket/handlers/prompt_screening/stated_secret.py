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
from collections.abc import Callable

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

NOUN = re.compile(
    rf"\b(?:(?P<word>(?:{_WORD_NOUN})s?)|(?P<pin>(?:{_PIN_NOUN})s?)"
    rf"|(?P<shaped>(?:{_SHAPED_NOUN})s?))\b",
    _FLAGS,
)
# "<noun> [for the office router] is [now set to] <value>"
_OWNER = r"(?:[ \t]{1,4}(?:for|of|to|on|in)(?:[ \t]{1,4}[\w'@.-]{1,30}){1,6}?)??"
_LINK = re.compile(
    _OWNER + r"(?:'s\b|\s{1,4}(?:is|was|are|were|as|will\s{1,4}be|has\s{1,4}been"
    r"|equals?(?:\s{1,4}to)?|reads|remains?|becomes?|became)\b|\s{0,4}[:=])"
    r"(?:\s{0,4}[:=]|\s{1,4}(?:now|currently|still|just|actually|also|not|simply"
    r"|set|changed|reset|updated|to|be|going)\b){0,5}\s{0,4}",
    _FLAGS,
)
# "set the password [for the router] to <value>"
_SET_BEFORE = re.compile(
    r"\b(?:(?:re)?set(?:s|ting)?|chang(?:e[sd]?|ing)|updat(?:e[sd]?|ing))\b[^.\n]{0,40}$",
    _FLAGS,
)
_TO = re.compile(_OWNER + r"[ \t]{1,4}to[ \t]{1,4}", _FLAGS)
# Algorithms by their real sizes: "rs1234" is not one.
_ALGORITHM_NAMES = (
    r"(?:aes-?(?:128|192|256)(?:-?(?:gcm|cbc|ctr|ccm))?|rsa-?(?:2048|3072|4096)"
    r"|sha-?(?:1|224|256|384|512)|hmac-?sha-?(?:1|256|384|512)|(?:hs|rs|es|ps)-?(?:256|384|512)"
    r"|ed(?:25519|448)|ecdsa-?p?(?:256|384|521)|chacha20(?:-?poly1305)?"
    r"|argon2(?:id|i|d)?|pbkdf2|md5|base64)"
)
# "16-characters", "SHA256-hashed": a description of a secret, not one.
_DESCRIPTION = re.compile(
    r"\d{1,4}-(?:characters?|chars?|digits?|letters?|bits?|bytes?)(?:-long)?"
    rf"|{_ALGORITHM_NAMES}-(?:signed|encrypted|hashed|based|encoded)",
    _FLAGS,
)
# A bare algorithm name after "key" or "token".
_ALGORITHM = re.compile(_ALGORITHM_NAMES, _FLAGS)


def tells_how_it_is_kept(value: str) -> bool:
    """ "SHA256-hashed", "ChaCha20-Poly1305": how a secret is kept or made, not one."""
    return bool(_DESCRIPTION.fullmatch(value) or _ALGORITHM.fullmatch(value))


def _words(text: str) -> frozenset[str]:
    """The whitespace-separated words of a block of text, as a set."""
    return frozenset(text.split())


# "Change your password to prevent attacks": a purpose, when more words follow.
_PURPOSE_VERBS = _words(
    """avoid block comply deter ensure enhance improve keep maintain meet
    prevent protect reduce secure stay stop strengthen"""
)
_MORE_WORDS = re.compile(r"[ \t]{1,4}[a-z]", _FLAGS)
# "The password is 123", but not "8 characters" or "8 to 64".
_NUMBER_VALUE = re.compile(
    r"\d+(?!\w|\.\d)(?!\s{0,3}(?:to\s{1,3}\d|(?:digits?|characters?|chars?|letters?"
    r"|numbers?|words?|bytes?|bits?|days?|or\s{1,3}(?:more|fewer|less|longer))\b))",
    _FLAGS,
)
_QUOTED = re.compile(r"([\"'`])([^\"'`\n]{3,80})\1")
_TOKEN = re.compile(r"[^\s,;\"'`<>()\[\]{}]{1,200}")
PIN_VALUE = re.compile(
    r"\d(?:[ -]?\d){2,}(?!\w|\.\d)"
    r"(?!\s{0,3}(?:digits?|characters?|chars?|numbers?)\b)",
    _FLAGS,
)
_SYMBOLS = frozenset("!@#$%^&*+=~|?")

# "use <value> as the password"
VALUE_AS = re.compile(
    r"(?<![^\s\"'`])(?P<value>[\"'`][^\"'`\n]{3,80}[\"'`]|[^\s,;\"'`]{1,200})"
    r"\s{1,4}as\s{1,4}(?:(?:the|a|an|your|my|our|their|its)\s{1,4})?"
    r"(?:(?:new|admin)\s{1,4})?(?P<noun>password|passcode|pass[ -]?phrase|secret|pin)\b",
    _FLAGS,
)
# "with the password <value>"
WITH_NOUN = re.compile(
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
_NOT_A_VALUE = _words(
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
    harder"""
)
_NOT_A_VALUE |= _words(
    """acceptable access automatically available being blank changed compromised
    completely complex complicated confidential configurable continue correct
    currently definitely deleted disabled empty enabled encrypted expire expired
    expiring exposed failing generally generated guessable hashed hidden important
    incorrect insecure invalid irrelevant leaked like locked log mandatory masked
    match memorable missing needed optional pending probably readable ready
    really reasonable reconfigured redacted regain rejected removed required
    reusing reused revoked rotated salted sensitive shared sign simple
    something stored typically unavailable unchanged unlock unused updated
    usually valid very visible well working auto defined generated
    insensitive self specific user verified"""
)
# "is salted with", "is required to": a verb, though not in the list above.
_VERB_FORM = re.compile(r"[a-z]{3,}(?:ed|ing)$")
_BEFORE_PREPOSITION = re.compile(
    r"\s{1,4}(?:to|from|in|by|with|when|if|after|before|at|on|using"
    r"|against|every|once|twice)\b",
    _FLAGS,
)
_NOT_A_LOGIN_VALUE = re.compile(r"(?:oauth|auth0|sha-?\d|ipv\d|2fa|mfa)|://", _FLAGS)
CURLY_QUOTES = {0x2019: "'", 0x201C: '"', 0x201D: '"'}


def is_shaped(value: str) -> bool:
    """Digits, symbols or a capital inside a word: not how prose is written."""
    return len(value) >= 4 and (
        any(c.isdigit() or c in _SYMBOLS for c in value)
        or re.search(r"[a-z][A-Z]", value) is not None
    )


def is_word_value(value: str, *, passphrase: bool = False, rest: str = "") -> bool:
    if _DESCRIPTION.fullmatch(value):
        return False
    if is_shaped(value):
        return True
    parts = [part for part in value.lower().split("-") if part]
    if len(value) < 4 or not all(part.isalpha() for part in parts):
        return False
    # "The passphrase is correct horse battery staple."
    if passphrase and parts == ["correct"]:
        return True
    # "auto-generated", "case-sensitive": every part before the last is ordinary.
    if (
        len(parts) > 1
        and all(part in _NOT_A_VALUE for part in parts[:-1])
        and _VERB_FORM.search(parts[-1])
    ):
        return False
    if _VERB_FORM.search(value.lower()) and _BEFORE_PREPOSITION.match(rest):
        return False
    return not all(part in _NOT_A_VALUE for part in parts)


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


def value_after_noun(text: str, noun: re.Match[str]) -> tuple[int, int] | None:
    """Where the value given for ``noun`` stands, or ``None`` when none is given."""
    link = _LINK.match(text, noun.end())
    set_to = False
    if link is None and _SET_BEFORE.search(
        text, max(0, noun.start() - 48), noun.start()
    ):
        link = _TO.match(text, noun.end())
        set_to = link is not None
    if link is None:
        return None
    start = link.end()
    if noun["pin"]:
        return (digits := PIN_VALUE.match(text, start)) and digits.span()
    quoted = _QUOTED.match(text, start)
    if quoted:
        return quoted.span(2) if noun["word"] or is_shaped(quoted[2]) else None
    token = _TOKEN.match(text, start)
    if token is None:
        return None
    value = token[0].rstrip(".:!?")
    span = (start, start + len(value))
    if (
        set_to
        and value.lower() in _PURPOSE_VERBS
        and _MORE_WORDS.match(text, start + len(token[0]))
    ):
        return None
    if noun["word"]:
        if value.isdigit():
            return span if _NUMBER_VALUE.match(text, start) else None
        given = is_word_value(
            value,
            passphrase="phrase" in noun[0].lower(),
            rest=text[start + len(value) : start + len(value) + 16],
        )
        return span if given else None
    if _DESCRIPTION.fullmatch(value) or _ALGORITHM.fullmatch(value):
        return None
    # "user:123" or "env/prod:api" is the name of a key, not its value.
    if re.fullmatch(r"[a-z_.-]{1,60}[:/][\w*.-]{1,60}", value):
        return None
    return span if len(value) >= 6 and is_shaped(value) else None


#: The other ways of giving a password in words: what its value loses at the end,
#: and what counts as a value there.
GIVEN_AFTER: tuple[tuple[re.Pattern[str], str, Callable[[str], bool]], ...] = (
    (WITH_NOUN, ".:!?", is_shaped),
    (_LOGIN_WITH, ".:", _login_value),
    (_BARE, ".:", _login_value),
    (_USER_AND_PASSWORD, ".:!?", is_word_value),
)


def states_a_secret(text: str) -> bool:
    """Whether ``text`` gives a password, passcode, PIN, secret or key in words."""
    # Tool inputs arrive JSON-encoded: an escaped newline is a space here.
    text = re.sub(r"\\[ntr]", " ", text).translate(CURLY_QUOTES)
    text = re.sub(r"\\{1,4}([\"'])", r"\1", text)
    if any(value_after_noun(text, noun) for noun in NOUN.finditer(text)):
        return True
    for found in VALUE_AS.finditer(text):
        value = found["value"]
        if found["noun"].lower() == "pin":
            if PIN_VALUE.fullmatch(value):
                return True
        elif value[0] in "\"'`" or is_shaped(value.rstrip(".:!?")):
            return True
    return any(
        is_given(m["value"].rstrip(trailing))
        for pattern, trailing, is_given in GIVEN_AFTER
        for m in pattern.finditer(text)
    )


__all__ = [
    "CURLY_QUOTES",
    "GIVEN_AFTER",
    "NOUN",
    "PIN_VALUE",
    "VALUE_AS",
    "WITH_NOUN",
    "is_shaped",
    "is_word_value",
    "states_a_secret",
    "tells_how_it_is_kept",
    "value_after_noun",
]
