# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hides in a file's text what a prompt is kept back for (OMN-28191).

A prompt with a secret in it is kept back whole. A file cannot be: ordinary code speaks
of tokens and passwords in many places, and a model must still be able to read the rest.
So the lines with a key or a password are hidden. What a prompt is kept back for besides,
such as a mail address, stays.

Three layouts are asked on their own, for no line of them reads as a name with a value: a
command list (``"--password", "x"``), Redis's ``requirepass x``, and a table whose header
names the column. Key blocks are known by their first line. A bold name in Markdown and
some of Ansible's names are asked once more as plain ones, and at the end the lines with a
short ``apikey`` or with a token as the person in an address are hidden too.

A value may go on below the line with its name: in brackets, in quotes, behind a ``+``
or deeper in YAML. Those lines are hidden with it. Then a second step looks for more
lines of the same values, and only adds to what the first one hides. This reads no
language fully. So a line that seems to hold a random key, a few lines below such a
name, is hidden too, however it is written. That is a guess. It may miss a key, most of
all one that looks like words or has only letters or only digits, and a short password
spread in a way not known here. It may also hide a line too many. A text that takes too
long, or whose secret has no line, is refused.
"""

from __future__ import annotations

import contextlib
import csv
import math
import re
import time
from bisect import bisect_right
from collections.abc import Callable, Iterator
from itertools import accumulate

from omnimarket.handlers.prompt_screening.named_secrets import gives_a_named_secret
from omnimarket.handlers.prompt_screening.sensitivity_gate import SECRET_CHECKS
from omnimarket.handlers.prompt_screening.stated_secret import states_a_secret
from omnimarket.models.file_secret_hide import (
    ModelCheckTimeLimit,
    ModelFileSecretHideRequest,
    ModelFileSecretHideResult,
)

#: Where a line ends. In "\\r\\n" the first sign stays with the line.
_LINE_END = re.compile(r"(\n|\r(?!\n))")
#: A whole key that is not public: of OpenSSL, OpenSSH, PGP, OpenVPN and ssh.com, and the
#: private part of a PuTTY file. One with no end is taken to go on to the end of the text.
_KEY_BLOCKS = (
    re.compile(
        r"-{4,5} ?BEGIN (?![^-\n]{0,60}PUBLIC)[\w .-]{0,60}?\b(?i:KEY)\b[\w .]{0,20}?-{4,5}"
        r"(?:(?!-{4,5} ?END )[\s\S])*+(?:-{4,5} ?END [\w .-]{0,60}?-{4,5})?"
    ),
    re.compile(
        r"Private-Lines:[ \t]{0,4}\d(?:(?!Private-(?:MAC|Hash):)[\s\S])*+"
        r"(?:Private-(?:MAC|Hash):[^\n]*)?"
    ),
)
#: A flag and its value as two entries of a list, in brackets and in YAML. The value is
#: only looked at, for it may be the next flag.
_IN_LISTS = (
    re.compile(
        r"(?ai)(?P<quote>[\"'`])--?(?P<name>[a-z][\w-]{0,79}+)(?P=quote)(?:\s{0,40},|(?=[ \t]))"
        r"(?=\s{0,80}(?P<its>[\"'`])(?P<value>(?:(?!(?P=its))[^\n]){1,200})(?P=its))"
    ),
    re.compile(
        r"(?aim)^[ \t]*+-[ \t]{1,8}[\"']?--?(?P<name>[a-z][\w-]{0,79}+)[\"']?[ \t\r]{0,8}\n"
        r"(?=(?:[ \t]*+\#[^\n]{0,200}\n){0,3}[ \t]*+-[ \t]{1,8}(?P<value>[^\n]{1,200}))"
    ),
)
#: Redis: a password as a setting, for a user, and as a flag of the server.
_REDIS = tuple(
    re.compile("(?aim)" + pattern)
    for pattern in (
        r"(?:^[ \t]{0,40}(?:\#[ \t]{0,8})?|\bconfig[ \t]{1,8}set[ \t]{1,8})"
        r"(?:requirepass|masterauth|sentinel[ \t]{1,8}auth-pass[ \t]{1,8}[^\s]{1,80})[ \t]{1,40}"
        r"([^\s\"'][^\s]{0,200}|\"[^\"\n]{1,200}\"|'[^'\n]{1,200}')[ \t\r]*(?:\#[^\n]*)?$",
        r"^[ \t]{0,40}user[ \t]{1,8}[^\s]{1,80}[ \t][^\n]{0,400}?(?<=[ \t])>([^\s]{1,200})",
        r"--(?:requirepass|masterauth)[ \t=]{1,40}[\"']?([^\s\"']{1,200})",
    )
)
#: A name whose value is a password, whatever it looks like.
_PASSWORD_FLAG = re.compile(
    r"(?ai)(?:[\w-]{0,60}[_-])?(?:pass(?:word|wd|phrase|code)?|pwd|requirepass|masterauth)"
)
_PASSWORD_COLUMN = re.compile(
    r"(?ai)(?!(?:has|is|no|needs|requires?|reset)_)(?:\w{1,60}_)?"
    r"(?:password|passwd|pwd|passphrase|passcode)"
    r"(?:_(?:\d{1,3}|plain|text|value|raw|hash|old|new))?"
)
#: Text that points to a value: the next flag, a variable, a template.
_POINTS = re.compile(r"-|\$(?:\w+$|[{(])|%\w+%|[<{]")
#: The name of a column: up to three words, and a remark in brackets.
_CELL = re.compile(r"[\w./#-]{1,40}(?: [\w./#-]{1,40}){0,2}(?: ?\([\w ]{1,20}\))?")
_RULED = re.compile(r":?-+:?")
#: Stands for a key: a column that may hold one is known by asking for this.
_LIKE_A_KEY = "Ab1" * 7
#: The end of a name that may be a secret's, and the sign that gives it a value.
_NAME = re.compile(
    r"(?ai)(?:key|token|secret|pass|pwd|credential|auth)[\w-]{0,79}+"
    r"(?:[\"'`]?\]?[ \t]{0,8}(:[ \t]{0,8}[\w\[\], |.]{1,80}=(?!=)|:=|=>|[=:]))?"
)
_NAME_ONLY = re.compile(r"[\w-]+")
#: What decides where a value ends: quotes, brackets, comments, ``<<EOF``.
_MARK = re.compile(
    r"\\.|\"\"\"|'''|[\"'`()\[\]{}]|(?:(?<=\s)|^)(?:\#|//)"
    r"|<<[-~]?[ \t]{0,4}[\"']?(?P<until>[A-Za-z_]\w{0,40})"
)
#: YAML before a value that stands below: a tag, an anchor, ``|`` or ``>``.
_YAML_ONLY = re.compile(r"(?:[!&]\S{0,80}[ \t]{0,8}){0,2}(?:[|>][-+\d]{0,3})?")
_YAML_NAME = re.compile(r"[\w.-]*")
#: What stands before a quote that opens a text, and is not the end of one.
_OPENS = re.compile(r"(?:^|[=:(\[{,+?]|\breturn)\s{0,80}[rbfuRBFU]{0,2}$")
#: A line of YAML or of an object with a name of its own.
_PAIR = re.compile(r"\s*(?:- )?[\"']?[\w.-]{1,80}[\"']?\s{0,8}:(?:\s|$)")
#: With texts and comments taken out: the line does more than give a value.
_CODE = re.compile(r"=>|[\w)]\s{0,8}\{|\s=\s|[^\s;]\s{0,8};\s{0,8}[^\s;]")
#: What a line starts with that is all comment.
_LEAD = re.compile(
    r"[ \t]{0,200}(?:(?:\#+|//+|\*(?!/)|--(?!-))(?=\s)|<!--(?=[^\n]{0,400}-->\s*\Z))"
)
#: A line that only parts what is above from what is below.
_PARTS = re.compile(r"\s{0,80}(?:\.{3}|-{3,80})\s*")
_COMMENT = re.compile(r"(?:^|(?<=\s))(?:\#|//).*")
#: A text in such code that is long and has no words: letters and digits mixed.
_RANDOM = re.compile(r"(?=[^\d]*\d)(?=[^A-Za-z]*[A-Za-z])[\w+=.~!@$%^&*-]{16,}")
#: What may be a random key, and the groups it falls into: a word, capitals, a number.
_LONG = re.compile(r"[\w+/=~-]{16,}", re.A)
_PART = re.compile(r"[A-Za-z0-9]+")
_GROUP = re.compile(r"[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
#: So many lines below a name, blank ones and comments not counted, may hold its key.
_NEAR = 8
#: So many words a phrase may have, with one on each line.
_PHRASE = 24
#: So many lines up a name is looked for, blank lines and comments with them.
_FAR = 40
#: On such a line: the value of what a line above names.
_ITS_VALUE = re.compile(
    r"\s{0,80}[\"']?(?:value|default)[\"']?\s{0,8}[:=]\s{0,8}(\S.*)"
)
#: ``#define NAME value``, ``ENV NAME value`` and ``<name>value`` over lines.
_DEFINES = re.compile(
    r"^\s{0,80}(?:\#\s{0,8}define|ENV|ARG)\s{1,8}(\w{1,80})\s{1,8}(?!=)"
)
_TAG = re.compile(
    r"(?ai)^\s{0,80}(?P<sign>)"
    r"<([\w.:-]{0,60}(?:key|token|secret|pass|pwd|credential|auth)[\w.:-]{0,60})>"
    r"(?=\s{0,80}[^\s<{])"
)
_TAG_IN_A_COMMENT = re.compile(
    _TAG.pattern.replace("(?P<sign>)", r"(?P<sign>(?:(?:\#+|//+|\*|--)\s{1,80})?)")
)
#: For the second step: a name of a secret, and where it may stand apart from its value.
_SECRET = r"[\w.:-]{0,60}(?:key|token|secret|pass|pwd|credential|auth)[\w.:-]{0,60}"
_SECRET_NAME = re.compile(rf"(?ai){_SECRET}")
_OPENED = re.compile(r"<([\w.:-]{1,80})(\s[^<>]{0,400})?(?<!/)>")
_NAMED = re.compile(r"""\s(?:name|key)=["']([^"'\n]{1,120})["']""")
_PAIRS = {
    ("key", "string"),
    ("name", "value"),
    ("dt", "dd"),
    ("th", "td"),
    ("td", "td"),
}
_VALUE_BELOW = re.compile(
    r"\s{0,80}(?:- )?[\"']?(?:value|default)[\"']?\s{0,8}[:=]\s{0,8}"
    r"(?:[|>][-+\d]{0,2}|<<[-~]?(\w{1,40}))?\s*"
)
_NAME_FIELD = re.compile(
    r"\s{0,80}(?:- )?(?:[\"']?(?:name|key)[\"']?\s{0,8}[:=]|variable\b)\s{0,8}"
    r"[\"']?([\w.:-]{1,120})[\"']?\s{0,8}[,{]?\s*"
)
#: A line with one run of a key and nothing else, as when a long key is wrapped.
_ALONE = re.compile(
    r"\s{0,80}[\"'`]?([\w+/~.-]{4,512}={0,2})[\"'`]?\s{0,4}[,\\]?\s{0,4}"
)
#: One run of a key on a line, and what may stand behind the last one of a wrapped key.
_RUN = re.compile(r"[\w+/~.-]{4,512}={0,2}")
_BEHIND_THE_LAST = re.compile(r"[^\w\s]{0,8}(?:\w{1,40}>[^\w\s]{0,8})?(?:\s\W{0,8})?")
_NUMBER = re.compile(r"\d+")
#: A text over lines whose quote has a mark of its language before it, as in ``@"``.
_MARKED_TEXT = re.compile(
    r"[:=(]\s{0,8}(?:(?:[@$]{1,2}|(?:u8|[uUL])?R|raw|[bc]?r\#{0,3}|\#{1,3})(\"{3}|[\"'])"
    r"|(?:%[qQwW]?|\bq[qw]?)([(\[{])|(\[=*\[)|('')\s*$)"
)
_CLOSES = {"(": ")", "[": "]", "{": "}"}
#: A value that grows: ``password += "..."``, ``.=`` or ``password = password + "..."``.
_GROWS = re.compile(
    r"\s{0,80}([\w.$-]{1,80}?)\s{0,8}(?:(?:\+|\.)=|=\s{0,8}\1\s{0,8}[+.])\s{0,8}(\S.*)"
)
#: What it adds: a text in quotes, or in a shell a word right behind the sign.
_ADDED = re.compile(
    r"(?:[\w$]{1,40}\s{0,8}[+.]\s{0,8}){0,3}(?:[bBrRfF]{0,2}|[$@]{1,2})[\"'`]"
)
#: A name in such a text, whose value stands elsewhere.
_FILLED = re.compile(r"\{[^{}\n]{0,200}\}")
_BARE = re.compile(r"[^\s\"'`(){}\[\]]{1,400}")
_GIVEN = re.compile(
    r"\s{0,80}(?:[\w$]{1,20}\s{1,8}){0,3}([\w$][\w.$-]{0,79}?)\s{0,8}[+.:]?="
)
#: So many lines such a text may have.
_MOST_LINES = 200
#: A line with a name and nothing behind it (``password:``, ``? password``), one with
#: signs only, and one with one word.
_NAME_ALONE = re.compile(
    rf"(?ai)[^\w?]{{0,80}}{_SECRET}[\"'`*]{{0,3}}\s{{0,8}}[:=]\W{{0,80}}"
    rf"|\s{{0,80}}\?\s{{1,8}}{_SECRET}\s{{0,80}}"
)
#: An entry of a list that reads as an id: its letters are of one case. A short one is an
#: id too, unless it looks random.
_ID = re.compile(r"\s{0,80}([\"'])(?:[a-z0-9_.-]{1,512}|[A-Z0-9_.-]{1,512})\1,\s{0,80}")
_SHORT_ID = re.compile(r"\s{0,80}([\"'])[\w+/=.-]{1,31}\1,\s{0,80}")
#: A line of a key that is wrapped so short that the line does not look random alone.
_SHORT = re.compile(r"[\w+/~.-]{1,31}={0,2}|={1,2}")
#: The first line of it beside the name, and a line of it with another sign.
_BESIDE = re.compile(r"[=:]\s{0,8}([\w+/~.-]{4,31})\s{0,8}$")
_OTHER_SIGN = re.compile(r"[^\s\"'`(){}\[\],;=:]{4,31}")
#: A name of code on a line of its own, as in a list of imports.
_CODE_NAME = re.compile(
    r"\s{0,80}(?=\w{4,60},)(?:[A-Z][a-z]{3,}|[A-Z][a-z]?|\d{1,3}[a-z]?){2,20},\s{0,80}"
)
#: A word that names a secret, with the letters around it, and words that only hold one.
_HOLDS_A_NAME = re.compile(
    r"(?ai)[a-z]{0,40}(?:key|token|secret|pass|pwd|credential|auth)[a-z]{0,40}"
)
_ONLY_A_WORD = re.compile(
    r"(?ai)unauthori[sz](?:ed|ation)|author(?:s|ed|ity|ities|ship)?"
)
_SIGNS = re.compile(r"[\s`:|>~-]{0,200}")
_WORD = re.compile(r"\s{0,80}[^\s=:<>(){}]{4,400}\s{0,80}")
#: What the last line of such a key holds, and a word or a name does not.
_MIXED = re.compile(r"\d|[+/=]|[a-z][A-Z]")
_CDATA = re.compile(r"<!\[CDATA\[|\]\]>")
#: An entry of a YAML list. The dash may stand alone.
_DASH = re.compile(r"[ \t]*-(?:\s|$)")
#: React's mark for an entry of a list, ``key={link.href}``: a name and no value.
_ENTRY = re.compile(r"(?<![\w.-])key=\{[A-Za-z_][\w.]{0,80}\}")
_IN_LINE = re.compile(r"/\*[^\n]{0,200}?\*/")
_ASSIGNMENT = re.compile(r"\s{0,80}[\w.-]{1,80}+\s{0,8}[=:](?!=)\s{0,8}[^\s=]")
_LITERAL = re.compile(r"\"([^\"\n]{1,400})\"|'([^'\n]{1,400})'|`([^`\n]{1,400})`")
#: At the end of a line, and at the start of the next one: the value goes on.
_GOES_ON = ("+", "\\", "||", "??", "=", " or")
_GOES_ON_BELOW = ("+", "||", "??", "? ", ": ", ".concat", "or ")
#: The same for a dot and for the signs of other languages, and only for the second step
#: (``_WhatGoesOn``).
_DOTS = (" .", "'.", '".', "<<", "<>", " ..", " &")
_DOTS_BELOW = (". '", '. "', "<<", "<>", ".. ", "& ")
#: A comment also when nothing follows its sign, or no space does.
_ANY_LEAD = re.compile(
    r"[ \t]{0,200}(?:(?:\#+|//+|\*(?!/)|--(?!-))(?=\s|\Z)|<!--(?=[^\n]{0,400}-->\s*\Z)"
    r"|(?:\#(?!(?:define|include|if|ifn?def|el\w+|endif|undef|pragma|error)\b)|//)"
    r"(?=[\w\"'$]))"
)
#: A name, a call or a number that is joined to a piece, and the sign that joins them.
_JOINED = r"\(?[\w.$\[\]]{1,120}(?:\([^()\"'`\n]{0,80}\))?\)?"
_JOINS = r"\s{0,8}(?:\+|\|\||\?\?|\bor\b)\s{0,8}"
#: On the next line: a text that may be a piece of the value above.
_PIECE = re.compile(
    r"(?:(?:\+|\|\||\?\??|:|\.concat|or\b|\.{1,2}|<<|<>|&)\s{0,8})?"
    rf"(?:{_JOINED}{_JOINS}){{0,4}}\(?[rbfuRBFU]{{0,2}}[\"'`]"
)
#: A line with nothing but such names. A piece may follow below.
_NAMES = re.compile(
    rf"(?:{_JOINS}|\.\s{{0,8}})?{_JOINED}(?:{_JOINS}{_JOINED}){{0,4}}"
    r"(?:\s{0,8}(?:\+|\|\||\?\?|\\)|\s{1,8}(?:or|\.))?"
)
#: The letters that mark a text, as in ``f"``.
_LETTERS = re.compile(r"[rbfuRBFU]{1,2}(?=[\"'])")
#: PowerShell's backtick at the end of a line: the next line goes on.
_TICK = re.compile(r"(?<=[+\"')\w])\s{1,8}`\s*$")
#: At the end of a line: a word is broken here.
_BROKEN = re.compile(r"[^\s\\]\\$")
#: Before a quote that opens a piece of the value, or a text that holds it.
_OPENS_A_PIECE = re.compile(
    r"(?:\A|[=:(\[{+?|.]|\breturn|\A\s{0,40}-)\s{0,40}[rbfuRBFU]{0,2}$"
)
#: An apostrophe, as in ``it's``. A letter alone may also be the mark of a text.
_IN_A_WORD = re.compile(r"(?<=\w)(?<!\b[rbfuRBFU])(?<!\b[rbfuRBFU]{2})'")
#: The end of a piece that the next one may go on from: a key holds no space at its end.
_PIECE_ENDS = re.compile(rf"(?<!\s)(?<!\\n)[\"'`][)\]]?(?:{_JOINS}{_JOINED}){{0,4}}$")
#: The start of a row in a table with quotes. The next row is none of its value.
_CELLS = re.compile(r"\s{0,80}[\"'][^\"'\n]{0,400}[\"'][,;\t|][\"']")
#: A value without quotes, behind a name or in a list: deeper lines below go on with it.
_PLAIN = re.compile(
    r"\s{0,80}(?:(?:export\s{1,8}|- )?[\"']?[\w.-]{1,80}+[\"']?\s{0,8}[:=]|- )"
    r"\s{0,8}+(?![\"'`(\[{])[^\n]*[^\s,;:{\[(\\]\s*"
)
#: Line breaks that ``split("\n")`` leaves in a line. They are asked as spaces.
_OTHER_BREAKS = str.maketrans(dict.fromkeys("\x1c\x1d\x1e\x85\u2028\u2029", " "))
#: A colour, raw or as code writes it. It may stand inside a key or its name.
_COLOURS = re.compile(r"(?:\x1b|\\{1,4}(?i:x1b|u001b|0?33|e))\[[\d;:?]{0,80}[A-Za-z]")
#: Another sign written in letters and digits, as in ``\\nghp_...``. A key right behind it
#: does not start a word, so it is also looked for with a space there.
_ESCAPES = re.compile(
    r"\\(?:[nrtfvb]|[0-7]{1,3}|u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2})|%[0-9A-Fa-f]{2}"
)
#: The marks behind a bold name in Markdown, also when its colon stands inside them.
_BOLD = re.compile(
    r"(?<=\w)(?:\*{1,3}|_{2,3})(?=[\s:]|$)|(?<=\w:)(?:\*{1,3}|_{2,3})(?=\s|$)"
)
#: Ansible's names that end in ``pass`` or ``password``. In capitals any value counts that
#: points to no other.
_ANSIBLE = re.compile(
    r"(?ai)(?<![A-Za-z0-9])ansible_(?:\w{0,40}_)?pass(?:word)?"
    r"(?=[\"']?\]?[ \t]{0,8}[=:]"
    r"(?![ \t]{0,8}!vault[ \t]{0,8}(?:[|>]|\n?\Z)))"
)
#: ``apikey`` with a value that is not in quotes: a short one counts as a password would.
_API_KEY = re.compile(
    r"(?ai)apikey[ \t]{0,8}[=:][ \t]{0,8}([^\s\"'`,;=][^\s\"'`,;]{0,159})"
)
#: The person in a web address. A token may stand there, with any password behind it.
_PERSON = re.compile(
    r"(?a):(?:\\?/){2}([^\s/:@\"'`]{16,512})(?::[^\s/@\"'`]{0,160})?@(?=[\w\[${%<])"
)
#: How much one check may cost before the text is refused. A character that is walked or
#: asked costs 1; measured, a question costs about 200 besides, and a step about 15.
_MOST_COST = 8_000_000
_QUESTION = 200
_STEP = 15
#: A command to sign in, where a question looks for the password for a long way: each one
#: costs about 600 more.
_SIGN_IN = re.compile(
    r"(?ai)\b(?:docker|podman|az|oc|helm|skopeo|buildah)\s(?=[^\n]{0,60}?\blogin\b)"
)
_FOR_A_SIGN_IN = 600


_NO_LIMIT = ModelCheckTimeLimit(most_seconds=math.inf, seconds_for_a_character=0)


class SecretNotPlacedError(ValueError):
    """The text may hold a secret, and no lines can be named that hold it."""


class TooMuchToCheckError(SecretNotPlacedError):
    """The check would take too long. Nothing is said of what the text holds."""


def _forms(text: str) -> tuple[str, str, str, str]:
    """What ``text`` reads as: without its colours, with a space for each, and both with
    a space for each escape too. Never with the colours in it: behind ``password:`` one
    would pass for the value, and the value below would stay. No form goes over the end
    of a line, so the forms of a text are those of its lines."""
    text = text.translate(_OTHER_BREAKS)
    without, spaced = _COLOURS.sub("", text), _COLOURS.sub(" ", text)
    return without, spaced, _ESCAPES.sub(" ", without), _ESCAPES.sub(" ", spaced)


def holds_a_secret(text: str) -> bool:
    """Whether ``text``, as it stands, gives a key, a password or a token."""
    return (
        any(pattern.search(text) for pattern, _label in SECRET_CHECKS)
        or states_a_secret(text)
        or gives_a_named_secret(text)
    )


class _Budget:
    """Counts the steps and questions of one check, and refuses the text at a limit.

    The count is what a check takes on most texts. The second limit is the time of the
    processor for this thread, looked at with each step. A question that runs is not
    stopped, so its time must grow in step with its text.
    """

    def __init__(self, limit: ModelCheckTimeLimit) -> None:
        self._limit = limit
        self._cost = 0
        self._start = time.thread_time()

    def spend(self, characters: int) -> None:
        """Counts a step that looks at so many characters."""
        self._cost += characters + _STEP
        self.foresee(0)

    def foresee(self, characters: int) -> None:
        """Refuses when a question of so many characters would go over a limit. It counts
        nothing, so it is for a text that is still to be made and then asked."""
        used = time.thread_time() - self._start
        most = characters * self._limit.seconds_for_a_character
        if (
            self._cost + characters > _MOST_COST
            or used + most > self._limit.most_seconds
        ):
            raise TooMuchToCheckError("the text takes too long to check")

    def ask(self, question: Callable[[str], bool], forms: set[str]) -> bool:
        for one in sorted(forms):  # a set has another order in each process
            signs = len(_SIGN_IN.findall(one))
            self.foresee(len(one))
            self.spend(len(one) + _QUESTION + signs * _FOR_A_SIGN_IN)
            if question(one):
                return True
        return False

    def reads_as_a_secret(self, text: str) -> bool:
        """Whether ``text`` gives one in any of its forms."""
        self.foresee(len(text))
        return self.ask(holds_a_secret, {one.rstrip() for one in _forms(text)})


def hide_secrets(text: str, limit: ModelCheckTimeLimit = _NO_LIMIT) -> str:
    """``text`` with a note in place of each run of lines that holds a secret.

    The number of lines stays the same.
    """
    budget = _Budget(limit)
    parts = _LINE_END.split(text)
    lines, ends = parts[::2], [*parts[1::2], ""]
    bare = [_COLOURS.sub("", line) for line in lines]
    plain = [_ANSIBLE.sub("ANSIBLE_PASSWORD", _BOLD.sub("", line)) for line in bare]
    hidden = _rows(lines, bare, set(), budget)
    if plain != bare:
        hidden = _rows(plain, plain, hidden, budget)
    hidden |= _with_a_short_key(bare, budget)
    hidden |= _what_goes_on(plain, hidden, budget)
    shown = _with_notes(lines, hidden)
    return "".join(map("".join, zip(shown, ends, strict=True)))


def _rows(
    lines: list[str], plain: list[str], known: set[int], budget: _Budget
) -> set[int]:
    """The rows with a secret, those ``known`` before too. ``plain`` holds the lines
    without colours."""
    values = _Values(plain, budget)
    hidden = _in_blocks_and_lists(plain, budget) | values.in_tables(plain)
    for at in range(len(lines)):
        if at not in hidden:
            hidden.update(values.secret_from(at))
        hidden.update(values.keys_near(at))
    hidden |= known
    while True:
        shown = _with_notes(lines, hidden)
        everything = list(range(len(lines)))
        # A blank line or a comment between a name and its value hides neither.
        telling = [at for at in everything if values.tells(at) or at in hidden]
        found = values.placed(shown, everything)
        if not found and telling != everything:
            found = values.placed(shown, telling)
        if not found:
            return hidden
        if not found - hidden:
            raise SecretNotPlacedError("no lines can be named for the secret in it")
        for at in sorted(found - hidden):
            if at not in hidden:
                hidden.update(values.only_value(at, values.end_of(at)))


def _what_goes_on(lines: list[str], hidden: set[int], budget: _Budget) -> set[int]:
    """The lines on which the values of the ``hidden`` ones go on. A line can be hidden
    for a reason that says nothing of where its value ends."""
    values = _WhatGoesOn(lines, budget)
    found = hidden | values.in_yaml_blocks()
    found |= values.in_elements() | values.beside_their_names()
    found |= values.in_comments() | values.words_below(hidden)
    found |= values.that_grow(found)
    tags = {at for at, line in enumerate(lines) if _TAG_IN_A_COMMENT.match(line)}
    end = -1
    for at in sorted(hidden | tags):
        if at < end:  # inside a value that is found to its end
            continue
        its = values.secret_from(at)
        if at in hidden and at not in its:
            its |= values.known_at(at)
        if at in its:
            end = values.only_value(at, values.end_of(at))[-1]
        found |= its
    # These have a known end, so nothing is followed from there.
    known = values.in_marked_texts() | values.in_short_lines()
    return values.with_the_rest(found) | known


def _with_a_short_key(lines: list[str], budget: _Budget) -> set[int]:
    """The rows with a short ``apikey``, or with a token as the person in an address."""
    return {
        at
        for at, line in enumerate(lines)
        for given, name in ((_API_KEY, "db_pass"), (_PERSON, "tokens"))
        if any(
            budget.ask(gives_a_named_secret, {f"{name}={one}"})
            for one in given.findall(line)
        )
    }


def _in_blocks_and_lists(lines: list[str], budget: _Budget) -> set[int]:
    """The lines of key blocks, and those with the password of a list or of Redis."""
    text = "\n".join(lines)
    starts = list(accumulate((len(line) + 1 for line in lines), initial=0))
    found = [block.span() for blocks in _KEY_BLOCKS for block in blocks.finditer(text)]
    found += [
        flag.span("value")
        for flags in _IN_LISTS
        for flag in flags.finditer(text)
        if _gives_a_secret(flag["name"], flag["value"], budget)
    ]
    found += [
        one.span(1)
        for given in _REDIS
        for one in given.finditer(text)
        if not _POINTS.match(one[1].strip("\"'"))
    ]
    return {
        row
        for start, end in found
        for row in range(bisect_right(starts, start) - 1, bisect_right(starts, end - 1))
    }


def _gives_a_secret(name: str, value: str, budget: _Budget) -> bool:
    """Whether the flag ``name`` is given its secret, not a variable or another flag."""
    value = value.strip().strip("\"'`")
    if not value or _POINTS.match(value):
        return False
    if not _PASSWORD_FLAG.fullmatch(name):
        return budget.reads_as_a_secret(f'{name} = "{value}"')
    return any(map(str.isdigit, value)) or budget.reads_as_a_secret(
        f'password = "{value}"'
    )


def _header(line: str, budget: _Budget) -> tuple[str, int, dict[int, str]]:
    """For the header of a table: what parts its cells, how many there are, and the names
    of those that may hold a secret. No names for any other line."""
    if not _NAME.search(line):
        return "", 0, {}
    line = re.sub(r"^\ufeff?(?:#+[ \t]*)?", "", line).rstrip("\r")
    for sign in ",;\t|":
        if sign not in line:
            continue
        cells = [one.strip(" \t'") for one in _row(line, sign)]
        framed = sign == "|" and not cells[0] and not cells[-1]
        named = cells[1:-1] if framed else cells
        if len(named) < 2 or not all(map(_CELL.fullmatch, named)):
            continue
        names = {
            at: re.sub(r"\W+", "_", cell).strip("_") for at, cell in enumerate(cells)
        }
        return (
            sign,
            len(cells),
            {
                at: name
                for at, name in names.items()
                if _PASSWORD_COLUMN.fullmatch(name)
                or (name and budget.reads_as_a_secret(f'{name} = "{_LIKE_A_KEY}"'))
            },
        )
    return "", 0, {}


def _row(line: str, sign: str) -> list[str]:
    try:
        return next(csv.reader([line], delimiter=sign, skipinitialspace=True), [""])
    except csv.Error:  # a cell too long to be the name of a column
        return [""]


def _is_open(lines: list[str], sign: str) -> bool:
    """Whether a quote in the last row of a table has no end."""
    try:
        list(csv.reader(lines, delimiter=sign, skipinitialspace=True, strict=True))
    except csv.Error:
        return True
    return False


def _with_notes(lines: list[str], hidden: set[int]) -> list[str]:
    shown = list(lines)
    for at in sorted(hidden):
        end = "\r" if lines[at].endswith("\r") else ""
        shown[at] = end
        if at - 1 not in hidden:
            count = 1
            while at + count in hidden:
                count += 1
            what = "this line" if count == 1 else f"{count} lines here"
            shown[at] = f"[onex hid {what}: a key or password may stand there]{end}"
    return shown


class _Values:
    """Where the values in the lines of one text end."""

    _lead = _LEAD
    _tags = _TAG

    def __init__(self, lines: list[str], budget: _Budget) -> None:
        lines = _as_given(lines, self._tags)
        self._all = self._lines = lines
        self._end = len(lines)
        self._budget = budget
        self._read: dict[str, tuple[str, ...]] = {}
        #: The same without the comment signs, and where each block of comments ends:
        #: a value in a comment ends with it.
        self._comments: dict[int, int] = {}
        self._uncommented = list(lines)
        for at in range(len(lines) - 1, -1, -1):
            if lead := self._lead.match(lines[at]):
                self._comments[at] = self._comments.get(at + 1, at + 1)
                self._uncommented[at] = " " * lead.end() + lines[at][lead.end() :]
        #: Of the value whose end was asked last: its lines inside a quote, and
        #: whether names of their own stand in it, as in YAML and in an object.
        self._quoted: set[int] = set()
        self._names = False
        #: Whether a line seems to hold a random key, for those asked so far.
        self._random: dict[int, bool] = {}

    def tells(self, at: int) -> bool:
        """Whether the line is more than blank or a comment."""
        return at not in self._comments and bool(self._all[at].strip())

    def placed(self, shown: list[str], rows: list[int]) -> set[int]:
        """The lines among ``rows`` that hold a secret in ``shown``, by halving.

        It asks of the whole first. A secret in it that no lines can be named for is
        given as all lines, and the caller refuses the text.
        """

        for row in rows:
            if shown[row] not in self._read:
                self._read[shown[row]] = _forms(shown[row])
        read = list(zip(*(self._read[shown[row]] for row in rows), strict=True))

        def holds(first: int, last: int) -> bool:
            forms = {"\n".join(lines[first:last]).rstrip() for lines in read}
            return self._budget.ask(holds_a_secret, forms)

        def halve(start: int, end: int) -> set[int]:
            if start >= end or not holds(start, end):
                return set()
            if end - start == 1:
                return {rows[start]}
            middle = (start + end) // 2
            found = halve(start, middle) | halve(middle, end)
            if found:
                return found
            # It goes over the middle: the shortest run of rows around it.
            low, high = start, middle
            while low < high:
                half = (low + high + 1) // 2
                low, high = (half, high) if holds(half, end) else (low, half - 1)
            first = low
            low, high = middle, end
            while low < high:
                half = (low + high) // 2
                low, high = (low, half) if holds(first, half) else (half + 1, high)
            return set(rows[first:low])

        return halve(0, len(rows))

    def in_tables(self, lines: list[str]) -> set[int]:
        """The rows of tables with something in a column for passwords, or a key."""
        hidden: set[int] = set()
        bare = [line.rstrip("\r") for line in lines]
        at, top = 0, True
        while at + 1 < len(lines):
            head, below = lines[at], lines[at + 1]
            parted = any(0 < head.count(one) <= below.count(one) for one in ",;\t|")
            sign, size, names = _header(head, self._budget) if parted else ("", 0, {})
            if not names or not head.count(sign) <= below.count(sign):
                top = top and not self.tells(at)
                at += 1
                continue
            passwords = {
                at for at, name in names.items() if _PASSWORD_COLUMN.fullmatch(name)
            }
            start = at + 1
            for row, end in self._rows(bare, at + 1, sign):
                # A table at the top is the whole file; another ends where rows end.
                if len(row) < 2 and not top:
                    self._budget.spend(sum(map(len, lines[start:end])))
                    break
                self._budget.spend(len(names))
                its = range(start, end)
                start = its.stop
                cells = [row[one].strip() if one < len(row) else "" for one in names]
                if (passwords and len(row) > size) or any(
                    cell and not _RULED.fullmatch(cell)
                    if column in passwords
                    else self._is_key(name, cell)
                    for (column, name), cell in zip(names.items(), cells, strict=True)
                ):  # the sign stands in a value too
                    hidden.update(its)
            at, top = start, False
        return hidden

    def _rows(
        self, lines: list[str], start: int, sign: str
    ) -> Iterator[tuple[list[str], int]]:
        """The rows from ``start`` on, each with the line after it. A quote that never
        ends is a sign like any other: it would take all that follows for one cell."""
        below = map(lines.__getitem__, range(start, len(lines)))  # a slice is a copy
        reader = csv.reader(below, delimiter=sign, skipinitialspace=True)
        done = start
        with contextlib.suppress(csv.Error):  # a cell too long to be one
            for row in reader:
                end = start + reader.line_num
                if end == len(lines) and _is_open(lines[done:], sign):
                    break
                yield row, end
                done = end
        self._budget.spend(sum(map(len, lines[done:])))
        for at, line in enumerate(lines[done:], done + 1):
            yield [cell.strip(' \t"') for cell in line.split(sign)], at

    def _is_key(self, name: str, cell: str) -> bool:
        """Whether a cell holds the key or token its column is named for. A column
        that is only called "key" more often holds names than keys."""
        if len(cell) < 6 or " " in cell:
            return False
        if name.lower() in ("key", "keys") and not _looks_random(cell):
            return False
        return self._budget.reads_as_a_secret(f'{name} = "{cell[:400]}"')

    def keys_near(self, at: int) -> set[int]:
        """The line ``at`` and those just below, where a key seems to stand under a name."""
        name = _NAME.search(self._all[at])
        if name is None:
            return set()
        word = _NAME_ONLY.match(name[0])
        near, last = [at], at
        while len(near) <= _NEAR and last + 1 < len(self._all):
            last += 1
            self._budget.spend(1)
            if self.tells(last):
                near.append(last)
        hidden = set()
        for number in near:
            if self._holds_random(number):
                hidden.add(number)
            its = _ITS_VALUE.match(self._all[number]) if number > at and word else None
            if (
                its
                and word
                and self._budget.reads_as_a_secret(f"{word[0]} = {its[1][:400]}")
            ):
                hidden.add(number)
        return hidden

    def _holds_random(self, at: int) -> bool:
        if at not in self._random:
            self._budget.spend(len(self._all[at]))
            runs = _LONG.findall(self._all[at])
            self._random[at] = any(map(_looks_random, runs))
        return self._random[at]

    def _stand_on(self, at: int) -> None:
        """A value in a comment is read without the signs of the comment, to its end."""
        self._lines = self._uncommented if at in self._comments else self._all
        self._end = self._comments.get(at, len(self._all))

    def _name(self, at: int) -> re.Match[str] | None:
        """The last name on the line that is given a value, or the first name."""
        self._stand_on(at)
        self._budget.spend(len(self._lines[at]))
        names = list(_NAME.finditer(self._lines[at]))
        given = [name for name in names if name[1]]
        return given[-1] if given else names[0] if names else None

    def secret_from(self, at: int) -> set[int]:
        """The lines from ``at`` on with the value of its name, when that is a secret."""
        name = self._name(at)
        if name is None or not name[1]:
            return set()
        line = self._lines[at]
        end = self.end_of(at)
        if end == at:
            return set()
        head = line[: name.end()][-200:]
        value = self.only_value(at, end)
        pieces = self._pieces(at, name.end())
        for number in value[1:]:
            pieces += self._pieces(number, 0)
        # As if each piece, and all of them together, stood on the line of the name.
        pieces.append("".join(pieces)[:400])
        hidden = set(value) if self._gives_one(head, pieces) else set()
        # Below that stands code, or a name for each value: line by line.
        first = self._next(at)
        deep = _depth(self._lines[first]) if first is not None else 0
        for number in range(value.stop, end + 1):
            below = self._lines[number]
            pair = _PAIR.match(below) if self._names else None
            near = pair if pair and _depth(below) == deep else None
            pieces = [
                one
                for one in self._pieces(number, near.end() if near else 0)
                if near or _RANDOM.fullmatch(one) or _looks_random(one)
            ]
            if pieces and self._gives_one(head, pieces):
                hidden.add(number)
        return hidden

    def _gives_one(self, head: str, pieces: list[str]) -> bool:
        """Whether a piece behind ``head`` gives a secret. The text to ask can be far
        longer than the file, so its length is looked at before it is made."""
        self._budget.foresee(sum(map(len, pieces)) + len(pieces) * (len(head) + 4))
        asked = "\n".join(f'{head} "{one}"' for one in pieces)
        return self._budget.reads_as_a_secret(asked)

    def only_value(self, at: int, end: int) -> range:
        """The lines from ``at`` on that hold nothing but the value."""
        name = self._name(at)
        start = name.end() if name and name[1] else 0
        for number in range(at, end + 1):
            line = self._lines[number][start if number == at else 0 :]
            self._budget.spend(len(line))
            if number in self._quoted:
                continue
            code = _COMMENT.sub("", _LITERAL.sub("", line))
            if number == at and not start:
                code = code.partition(" = ")[2]
            if _CODE.search(code) or (
                self._names and number > at and _PAIR.match(line)
            ):
                return range(at, max(number, at + 1))
        return range(at, end + 1)

    def _pieces(self, number: int, start: int) -> list[str]:
        """The texts on a line; without one, all that stands there."""
        part = self._lines[number][start:]
        self._budget.spend(len(part))
        found = ["".join(one) for one in _LITERAL.findall(part)]
        return found or [part.strip().removeprefix("- ").replace('"', "")[:400]]

    def end_of(self, at: int) -> int:
        """The last line of the value that starts on the line ``at``."""
        name = self._name(at)
        line = self._lines[at]
        sign = name[1] if name else None
        start = name.end() if name and sign else 0
        self._quoted.clear()
        end, value = self._walk(at, start)
        self._names = value.lstrip("([ ").startswith("{")
        if name is None or sign is None:
            return end
        in_yaml = sign == ":" and bool(
            _YAML_NAME.fullmatch(line[: name.start()].lstrip(" \t-\"'"))
        )
        self._names |= in_yaml
        if not value or (in_yaml and _YAML_ONLY.fullmatch(value)):
            if sign == ":" and not in_yaml:  # ``if password:`` gives no value
                return end
            return max(end, self._below(at, in_yaml))
        if (in_yaml or sign == "=") and end == at and value[-1] not in ",;:{[(":
            return self._deeper(at, at)
        return end

    def _below(self, at: int, in_yaml: bool) -> int:
        """The end of a value of which nothing stands on the line ``at`` itself."""
        first = self._next(at)
        if first is None:
            return at
        line = self._lines[first]
        if _indent(line) > _indent(self._lines[at]):
            return max(self._walk(first, 0)[0], self._deeper(at, first))
        if in_yaml and _DASH.match(line):
            last = first
            while (after := self._next(last)) is not None and (
                _indent(self._lines[after]) > _indent(line)
                or (
                    _indent(self._lines[after]) == _indent(line)
                    and _DASH.match(self._lines[after])
                )
            ):
                self._budget.spend(len(self._lines[after]))
                last = after
            return last
        return at if _ASSIGNMENT.match(line) else self._walk(first, 0)[0]

    def _deeper(self, at: int, last: int) -> int:
        deep = _indent(self._lines[at])
        while (after := self._next(last)) is not None and _indent(
            self._lines[after]
        ) > deep:
            self._budget.spend(len(self._lines[after]))
            last = after
        return last

    def _next(self, at: int) -> int | None:
        """The next line that is not blank, nor a comment outside of one."""
        for number in range(at + 1, self._end):
            self._budget.spend(1)
            if self._lines is self._all and number in self._comments:
                continue
            if self._lines[number].strip():
                return number
        return None

    def _walk(self, at: int, start: int) -> tuple[int, str]:
        """Where what starts at ``start`` ends, and its text on the line ``at``."""
        number, depth, quote = at, 0, self._open_quote(at, start)
        inside = bool(quote)
        value: str | None = None
        while True:
            line = self._lines[number]
            text = line[start:] if number == at else line
            self._budget.spend(len(text))
            code, until, opened = text, "", 0
            for mark in _MARK.finditer(text):
                what = mark[0]
                if quote:
                    if what == quote:
                        quote = ""
                elif what[0] == "\\":
                    continue
                elif mark["until"]:
                    until = mark["until"]
                elif what[0] in "\"'`":
                    quote, opened = what, mark.start()
                elif what in "([{":
                    depth += 1
                elif what in ")]}":
                    if start and not depth and number == at:
                        # It was open before the value, which ends here.
                        return at, value or text[: mark.start()].strip()
                    depth = max(0, depth - 1)
                else:  # a comment: the rest of the line is none of the value
                    code = text[: mark.start()]
                    break
            if (opened and not _OPENS.search(text[:opened][-90:])) or inside:
                quote = ""  # an apostrophe, or the end of a text above
            inside = False
            code = code.strip()
            if value is None:
                value = code
            while until and number + 1 < self._end:
                number += 1
                self._quoted.add(number)
                self._budget.spend(len(self._lines[number]))
                if self._lines[number].strip() == until:
                    until = ""
            if quote or depth:
                if number + 1 >= self._end:
                    return number, value
                number += 1
                if quote:
                    self._quoted.add(number)
                continue
            after = self._next(number) if code or number > at else None
            if after is None:
                return number, value
            if not self._goes_on(code, self._lines[after].lstrip()):
                return number, value
            number = after

    def _goes_on(self, code: str, below: str) -> bool:
        """Whether the value in ``code`` goes on with ``below``, the next line."""
        texts = code.endswith(('"', "'")) and below[:1] in ('"', "'")
        return (
            code.endswith(_GOES_ON)
            or below.startswith(_GOES_ON_BELOW)
            or (texts and below[:3] not in ('"""', "'''"))
        )

    def _open_quote(self, at: int, start: int) -> str:
        """The quote in which the name before ``start`` stands, if any."""
        quote, before = "", self._lines[at][:start]
        for mark in _MARK.finditer(before):
            if quote:
                quote = "" if mark[0] == quote else quote
            elif mark[0][0] in "\"'`" and _OPENS.search(
                before[max(0, mark.start() - 90) : mark.start()]
            ):
                quote = mark[0]
        return quote


class _WhatGoesOn(_Values):
    """The same for the second step, which only adds lines. So it may also read what the
    first one leaves out: more signs of comments, and dots that join two texts."""

    _lead = _ANY_LEAD
    _tags = _TAG_IN_A_COMMENT

    def in_yaml_blocks(self) -> set[int]:
        """The blocks of YAML (``|``, ``>``) with a secret for the name above theirs."""
        found: set[int] = set()
        above: list[tuple[int, int]] = []
        for at, line in enumerate(self._all):
            if not self.tells(at):
                continue
            deep = _depth(line)
            while above and above[-1][0] >= deep:
                above.pop()
            pair = _PAIR.match(line)
            kind = line[pair.end() :].strip() if pair else ""
            if above and kind and _YAML_ONLY.fullmatch(kind):
                name, top = self._name(above[-1][1]), self._all[above[-1][1]]
                its = range(at + 1, self._deeper(at, at) + 1)
                pieces = [one for number in its for one in self._pieces(number, 0)]
                if (
                    pieces
                    and name
                    and name[1]
                    and self._gives_one(top[: name.end()][-200:], pieces)
                ):
                    found.update(its)
            above.append((deep, at))
        return found

    def in_elements(self) -> set[int]:
        """The elements of XML with a secret for their name, for the one in ``name="..."``
        or for the text of the element just before, tags and all."""
        found: set[int] = set()
        lines = [
            (self._uncommented if at in self._comments else self._all)[at]
            for at in range(len(self._all))
        ]
        text = "\n".join(lines)
        if "</" not in text:
            return found
        starts = [0, *accumulate(len(line) + 1 for line in lines)]
        last_close = text.rfind("]]>")
        around, before, last = "", ("", ""), 0
        for tag in _OPENED.finditer(text):
            end = text.find("<", tag.end())
            while end >= 0 and text.startswith("<![CDATA[", end):
                if end > last_close:  # it is never closed
                    end = text.find("<", end + 1)
                    break
                end = text.find("<", text.find("]]>", end))
            self._budget.spend(max(end, tag.end()) - tag.start())
            its = text[tag.end() : end]
            closed = text.startswith(f"</{tag[1]}>", end)
            near = not text[last : tag.start()].strip()
            named = _NAMED.search(tag[2] or "")
            name = next(
                (
                    one
                    for one in (
                        tag[1],
                        named[1] if named else "",
                        before[1] if near and (before[0], tag[1]) in _PAIRS else "",
                        around if near and tag[1] in ("value", "string") else "",
                    )
                    if _SECRET_NAME.fullmatch(one)
                ),
                "",
            )
            around = name if not closed and not its.strip() else ""
            before, last = ("", ""), tag.end()
            if closed:
                before, last = (tag[1], its.strip()), end + len(tag[1]) + 3
                rows = range(
                    bisect_right(starts, tag.start()) - 1, bisect_right(starts, end)
                )
                # On one line the first step has asked it.
                if name and (len(rows) > 1 or name != tag[1]):
                    pieces = _CDATA.sub("", its).replace('"', "").split("\n")
                    if self._gives_a_value(name, pieces):
                        found.update(rows)
        return found

    def beside_their_names(self) -> set[int]:
        """The values below ``value:`` or ``default =`` whose name is a field above."""
        found: set[int] = set()
        for at, line in enumerate(self._all):
            if (field := _VALUE_BELOW.fullmatch(line)) is None or not at:
                continue
            self._stand_on(at)
            name = _NAME_FIELD.fullmatch(self._all[at - 1])
            if name is None or not _SECRET_NAME.fullmatch(name[1]):
                continue
            end = self._deeper(at, at)
            if field[1]:
                for end in range(at + 1, self._end):
                    self._budget.spend(len(self._all[end]))
                    if self._all[end].strip() == field[1]:
                        break
            its = range(at + 1, end + 1)
            if its and self._gives_a_value(
                name[1], [self._all[one].replace('"', "") for one in its]
            ):
                found.update(its)
        return found

    def in_comments(self) -> set[int]:
        """The random keys alone on a line of a comment, right below their name."""
        found = set()
        for at, end in self._comments.items():
            name = self._uncommented[at].rstrip()
            if at + 1 < end and name.endswith((":", "=")) and _NAME.search(name):
                self._budget.spend(len(name))
                run = _ALONE.fullmatch(self._uncommented[at + 1])
                if run and _looks_random(run[1]):
                    found.add(at + 1)
        return found

    def words_below(self, hidden: set[int]) -> set[int]:
        """The words on lines of their own below a name that was hidden alone."""
        found: set[int] = set()
        for name in hidden:
            if not _NAME_ALONE.fullmatch(self._all[name]):
                continue
            first = name + 1
            while first < len(self._all) and _SIGNS.fullmatch(self._all[first]):
                self._budget.spend(1)
                first += 1
            near = _PHRASE if "phrase" in self._all[name].lower() else _NEAR
            sizes: set[int] = set()
            for at in range(first, len(self._all)):
                line = self._all[at]
                self._budget.spend(len(line))
                if at >= first + near and len(sizes) > 1:
                    break  # words; lines of one length are a key, the last is shorter
                sizes.add(len(line.rstrip()))
                if at >= first + near and max(sizes) > len(self._all[first].rstrip()):
                    break
                if not _WORD.fullmatch(line) or _indent(line) != _indent(
                    self._all[first]
                ):
                    break
                if _SIGNS.fullmatch(line):
                    break
                found.add(at)
        return found

    def _lines_with(self, signs: str) -> Iterator[tuple[int, str]]:
        """The lines, without the sign of a comment, that hold one of the ``signs``."""
        for at, line in enumerate(self._all):
            if any(sign in line for sign in signs):
                self._budget.spend(len(line))
                yield at, self._uncommented[at] if at in self._comments else line

    def in_short_lines(self) -> set[int]:
        """The lines of a key that look random only together. They are of one length, the
        last may be shorter, and one may hold another sign. The name stands right above
        them or beside the first of them."""
        found: set[int] = set()
        at = 0
        while at < len(self._all):
            first, runs, other = at, [self._short_at(at)], ""
            at += 1
            while runs[0] and at < len(self._all):
                run = self._short_at(at)
                if not run and not other and at + 1 < len(self._all):
                    other = self._all[at].strip()  # one line may have another sign
                    if len(other) == len(runs[0]) and _OTHER_SIGN.fullmatch(other):
                        run = other if self._short_at(at + 1) else ""
                if not run or len(run) > len(runs[0]):
                    break
                runs.append(run)
                at += 1
                if len(run) < len(runs[0]):
                    break
            start = first
            beside = _BESIDE.search(self._all[first - 1][-400:]) if first else None
            if beside and len(beside[1]) == len(runs[0]):  # the first line of it
                start, runs = first - 1, [beside[1], *runs]
            # The one pass over the lines is not counted, only what is looked at closer.
            key = "".join(runs)[:400] if len(runs) > 1 else ""
            if len(key) < 16:
                continue
            self._budget.spend(len(key))
            if _looks_random(key) and self._stands_below_a_name(first):
                found.update(range(start, at))
        return found

    def _short_at(self, at: int) -> str:
        """The short run that stands alone on a line, if one does."""
        line = (self._uncommented if at in self._comments else self._all)[at]
        run = line.strip() if len(line) < 100 else ""
        return run if _SHORT.fullmatch(run) else ""

    def _stands_below_a_name(self, at: int) -> bool:
        """Whether the next line above, blank ones not counted, names a secret."""
        above = at - 1
        while above >= 0 and at - above <= _NEAR and _SIGNS.fullmatch(self._all[above]):
            above -= 1
        if above < 0:
            return False
        line = self._all[above][-400:]
        self._budget.spend(len(line))
        names = [name[0] for name in _HOLDS_A_NAME.finditer(line)]
        return any(not _ONLY_A_WORD.fullmatch(name) for name in names)

    def in_marked_texts(self) -> set[int]:
        """The texts over lines with a mark before their quote, from their name on."""
        found: set[int] = set()
        for at, line in self._lines_with("\"'([{"):
            self._stand_on(at)
            opens = _MARKED_TEXT.search(line)
            if opens is None or not _NAME.search(head := line[: opens.start() + 1]):
                continue
            mark = opens[opens.lastindex or 0]
            close = _CLOSES.get(mark) or mark.replace("[", "]")
            pieces = [line[opens.end() :]]
            if close in pieces[0]:
                continue  # on one line the first step has asked it
            for end in range(at + 1, min(at + _MOST_LINES, self._end)):
                self._budget.spend(len(self._lines[end]))
                if (
                    mark == "''"
                    and _ASSIGNMENT.match(self._lines[end])
                    and _indent(self._lines[end]) <= _indent(line)
                ):
                    break  # an empty text, and the next name
                text, closed, _ = self._lines[end].partition(close)
                pieces.append(text)
                if closed and (mark != "''" or not text.strip()):
                    if self._gives_a_value(head[-200:], pieces):
                        found.update(range(at, end + 1))
                    break
        return found

    def that_grow(self, hidden: set[int]) -> set[int]:
        """The lines that add to a value: the one before gave it and is hidden, or the
        line alone gives a secret."""
        found: set[int] = set()
        names: dict[str, int] = {}
        for at, line in self._lines_with("="):
            if (given := _GIVEN.match(line)) is None:
                continue
            name = given[1]
            if (more := _GROWS.fullmatch(line[:4000])) and _SECRET_NAME.search(name):
                if not _ADDED.match(more[2]) and not (
                    _BARE.fullmatch(more[2]) and f"+={more[2]}" in line
                ):
                    continue  # a call or a variable
                before = names.get(name, -1)
                added = _FILLED.sub("", more[2]).lstrip("bBrRfF").strip("\"'`;")
                if re.search(r"\w", added) and (
                    before in hidden
                    or before in found
                    or self._gives_a_value(name.lstrip("$"), [added])
                ):
                    found.add(at)
            names[name] = at
        return found

    def _gives_a_value(self, name: str, pieces: list[str]) -> bool:
        """Whether the pieces, or all of them together, are a secret for the name."""
        pieces = [one.replace('"', "").strip()[:400] for one in pieces if one.strip()]
        head = name if name.endswith(("=", ":", "(")) else f"{name} ="
        return bool(pieces) and self._gives_one(head, [*pieces, "".join(pieces)[:400]])

    def _end_of_run(self, at: int) -> int:
        """The last line of a key that is wrapped over lines, when it is one."""
        self._stand_on(at)
        line = self._lines[at]
        if _ID.fullmatch(line) or _CODE_NAME.fullmatch(line):
            return at
        if _SHORT_ID.fullmatch(line) and not _looks_random(line.strip("\"', \t")):
            return at
        end = self._last_run(at)
        return at if end > at and self._is_near_a_word_only(at) else end

    def _last_run(self, at: int) -> int:
        """The last line of such a key. The same stands before and
        behind the run on each of them, whatever it is. The runs are of one length, or
        look random too, and the last one may be shorter."""
        self._stand_on(at)
        first, (before, key, behind) = at, self._run_on(at)
        while len(key) >= 16 and at + 1 < self._end:
            its_before, run, its_behind = self._run_on(at + 1)
            if its_before != before or not _MIXED.search(run):
                break
            goes_on = len(run) == len(key) or _looks_random(run)
            if not goes_on or its_behind != behind:
                last = at > first and (goes_on or len(run) < len(key))
                ends = its_behind == behind or _BEHIND_THE_LAST.fullmatch(its_behind)
                return at + 1 if last and ends else at
            at += 1
        return at

    def _is_near_a_word_only(self, at: int) -> bool:
        """Whether a line was hidden only since a word above it holds ``auth``."""
        names: list[str] = []
        above, told = at, 0
        while above >= 0 and told <= _NEAR and at - above < _FAR:
            self._budget.spend(len(self._all[above]))
            if len(self._all[above]) > 600:  # not looked through, so nothing is told
                return False
            names += [name[0] for name in _HOLDS_A_NAME.finditer(self._all[above])]
            told += self.tells(above)
            above -= 1
        return (
            bool(names)
            and all(map(_ONLY_A_WORD.fullmatch, names))
            and not self._budget.reads_as_a_secret(self._all[at])
        )

    def _start_of_run(self, at: int) -> int:
        """The first line of such a key, when the runs above are of the same length."""
        self._stand_on(at)
        lead, in_a_comment = self._run_on(at), at in self._comments
        while (
            at
            and len(lead[1]) >= 32
            and (at - 1 in self._comments) == in_a_comment
            and (above := self._run_on(at - 1))[::2] == lead[::2]
            and len(above[1]) == len(lead[1])
            and _MIXED.search(above[1])
        ):
            at -= 1
        return at

    def _run_on(self, at: int) -> tuple[str, str, str]:
        """The longest run on a line, and what stands before and behind it. A number
        there may count the lines, and a quote or a comma may be missing on one."""
        line = self._lines[at]
        self._budget.spend(len(line))
        run = max(_RUN.finditer(line[:600]), key=lambda one: len(one[0]), default=None)
        if run is None or len(line) > 600:
            return "", "", ""
        before, behind = line[: run.start()], line[run.end() :]
        return (
            _NUMBER.sub("0", before).strip(" \t\"'`"),
            run[0],
            _NUMBER.sub("0", behind).strip(" \t\"'`,\\"),
        )

    def known_at(self, at: int) -> set[int]:
        """The lines of the value on the line ``at``, when the line alone gives one."""
        if not self._budget.reads_as_a_secret(self._all[at]):
            return set()
        return set(self.only_value(at, self.end_of(at)))

    def with_the_rest(self, rows: set[int]) -> set[int]:
        """``rows``, and the lines that go on with a text on one of them or lead to it."""
        found, last = set(rows), -1
        for at in sorted(rows):
            if at > last:  # else it is in what was followed
                last = self._end_of_run(self._last_piece(at))
                found.update(range(at, last + 1))
        for at in sorted(rows):
            if at - 1 not in found:
                found.update(range(self._start_of_run(at), at))
            below = at
            while (above := self._piece_above(below)) is not None:
                found.update(range(above, below))
                if above in rows:
                    break
                below = above
        return found

    def _last_piece(self, at: int) -> int:
        """The last line of the texts on the line ``at``. Where on it the secret stands is
        not known, so only what is surely the same text counts: deeper lines below a value
        without quotes, a quote that is still open, or the next piece in quotes."""
        self._stand_on(at)
        last, quote = at, ""
        deep, plain = _indent(self._lines[at]), _PLAIN.fullmatch(self._lines[at])
        while True:
            text = self._lines[last]
            self._budget.spend(len(text))
            if last + 1 < self._end and self._lines[last + 1].lstrip()[:1] in (
                '"',
                "'",
            ):
                text = _TICK.sub("", text)
            code, opened = text, -1
            for mark in _MARK.finditer(text):
                what = mark[0]
                if quote:
                    quote = "" if what == quote else quote
                elif what in ("#", "//"):  # the rest of the line is none of the value
                    code = text[: mark.start()]
                    break
                elif what[0] in "\"'`" and not _IN_A_WORD.match(text, mark.start()):
                    quote, opened = what, mark.start()
            if (
                quote
                and opened >= 0
                and (
                    self._closes_a_text(last, quote)
                    or (
                        not _OPENS_A_PIECE.search(text[:opened][-90:])
                        and not self._ends_soon(last, quote)
                    )
                )
            ):
                quote = ""  # an apostrophe, or the end of a text above
            if (below := self._next(last)) is None:
                return last
            under = self._lines[below]
            if not quote and (piece := self._piece_below(last, code)):
                below = piece
            elif not quote and not (
                plain
                and _indent(under) > deep
                and not _PAIR.match(under)
                and not _CODE.search(under)
            ):
                return last
            last = last + 1 if quote else below

    def _closes_a_text(self, at: int, quote: str) -> bool:
        """Whether a text from a line above is still open where ``quote`` stands. Where
        a line starts with the quote, or for three quotes, that cannot be told."""
        if len(quote) > 1:
            return False
        for above in range(at - 1, max(-1, at - 1 - _NEAR), -1):
            line = _TICK.sub("", self._lines[above])
            self._budget.spend(len(line))
            if quote in line:
                return (
                    not line.lstrip().startswith(quote)
                    and self._open_quote(above, len(line)) == quote
                )
        return False

    def _piece_below(self, at: int, code: str) -> int | None:
        """The next line with a piece that goes on with ``code``, on the line ``at``."""
        while (at_next := self._next(at)) is not None:
            below = self._lines[at_next].lstrip()
            self._budget.spend(len(below))
            if not self._is_next(code.strip(), below):
                return None
            if _BROKEN.search(code.strip()) or _PIECE.match(below):
                return at_next
            at, code = at_next, _COMMENT.sub("", below)
        return None

    def _piece_above(self, at: int) -> int | None:
        """The line above with a piece in quotes that goes on with the line ``at``."""
        self._stand_on(at)
        below = self._lines[at].lstrip()
        for above in range(at - 1, -1, -1):
            self._budget.spend(1)
            if (above in self._comments) != (at in self._comments):
                if at in self._comments:
                    return None
                continue
            if line := _COMMENT.sub("", self._lines[above]).strip():
                self._budget.spend(len(line))
                if not self._is_next(line, below):
                    return None
                broken = _BROKEN.search(line) and line[-2] not in "\"'`"
                if _LITERAL.search(line) or broken:
                    return above
                below = line
        return None

    def _is_next(self, code: str, below: str) -> bool:
        """Whether the text in ``code`` goes on with ``below``, the next line. Only texts
        in quotes, names that are joined to them, and broken words count."""
        if _BROKEN.search(code):
            return True
        code = _TICK.sub("", code)
        if _CELLS.match(code) and _CELLS.match(below):
            return False
        if below[:1] in ('"', "'") and _PAIR.match(below):
            return False  # it has a name of its own
        ends = code.rstrip("+\\|?.=<>&, ").removesuffix(" or")
        return bool(
            (_PIECE.match(below) or _NAMES.fullmatch(_COMMENT.sub("", below).strip()))
            and (_PIECE_ENDS.search(ends) or _NAMES.fullmatch(code))
            and self._goes_on(code, below)
        )

    def _ends_soon(self, number: int, quote: str) -> bool:
        """Whether a quote that may be an apostrophe is closed on one of the next lines."""
        for line in self._lines[number + 1 : min(number + 1 + _NEAR, self._end)]:
            self._budget.spend(len(line))
            if (found := line.find(quote)) >= 0:
                return not line[found + len(quote) :][:1].isalnum()
        return False

    def _goes_on(self, code: str, below: str) -> bool:
        below = below[mark.end() :] if (mark := _LETTERS.match(below)) else below
        return (
            super()._goes_on(code, below)
            or code.endswith(_DOTS)
            or below.startswith(_DOTS_BELOW)
        )

    def _next(self, at: int) -> int | None:
        after = super()._next(at)
        while (
            after is not None
            and self._lines is self._uncommented
            and self._lead.match(self._lines[after])
        ):  # a comment inside commented-out code
            after = super()._next(after)
        return after


def _depth(line: str) -> int:
    """How deep the name on a line stands, behind the sign of a list."""
    return _indent(line) + (2 if _DASH.match(line) else 0)


def _as_given(lines: list[str], tags: re.Pattern[str]) -> list[str]:
    """The lines without comments inside them, and each way to give a value as ``=``."""
    given, tag = [], ""
    for line in lines:
        if _PARTS.fullmatch(line):
            line = ""
        if "/*" in line:
            line = _IN_LINE.sub("", line)
        if "key={" in line:
            line = _ENTRY.sub("", line)
        if tag:
            if f"</{tag}>" in line:
                line, tag = line.replace(f"</{tag}>", '"""', 1), ""
        elif "<" in line and "</" not in line and (opened := tags.match(line)):
            tag = opened[2]
            line = f'{opened["sign"]}{tag} = """{line[opened.end() :]}'
        given.append(_DEFINES.sub(r"\1 = ", line))
    return given


def _looks_random(run: str) -> bool:
    """Whether ``run`` changes so often between words, capitals and numbers.

    Its groups are 2 to 3 characters long in a random key, and longer in a name. A sign
    between two groups, as in a date, is no such change. Without a number it must change
    more often, since a name of short words does so too.
    """
    groups = _GROUP.findall(run)
    size = sum(map(len, groups))
    changes = len(groups) - len(_PART.findall(run)) + 1
    longest = 4.2 if any(map(str.isdigit, groups)) else 2.6
    return size >= 16 and changes * longest >= size


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


class HandlerFileSecretHideCompute:
    """Hides what a model must not get of one file's text."""

    def handle(self, request: ModelFileSecretHideRequest) -> ModelFileSecretHideResult:
        try:
            shown = hide_secrets(request.text, request.time_limit)
        except TooMuchToCheckError:
            return ModelFileSecretHideResult(
                refused="file refused: too large to check for secrets"
            )
        except SecretNotPlacedError:
            return ModelFileSecretHideResult(refused="file with a secret in it refused")
        except Exception:  # a check that breaks lets nothing through
            return ModelFileSecretHideResult(
                refused="file refused: the check for secrets failed"
            )
        return ModelFileSecretHideResult(text=shown)
