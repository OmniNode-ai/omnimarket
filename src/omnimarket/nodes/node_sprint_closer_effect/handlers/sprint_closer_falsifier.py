# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Type a criterion's falsifier and say whether a passing check answers it. No model reads either.

A falsifier is a test run only when the whole of it is one test command that names what it runs, followed by nothing
but a closed set of statements about that same run (where it runs, that it fails on the base or when something is
broken). Anything else is undetermined, because the closer cannot tell which check would answer it, and an
undetermined falsifier leaves its criterion open.

A check answers a test falsifier only when it passed, dod_verify classed it as behaviour-proving, and the commands it
ran cover every target the falsifier names: the same path or a directory above it, with no narrower ``-k``, ``-m`` or
node selection, and only when the settings in front of it are the settings the falsifier asked for.

The rules for those settings, as frozen:

1. Every `&&` segment is judged by itself. Its prefix is the raw text before the test command; `uv run` and `python -m pytest` belong to the test command.
2. Legal forms: `env`, then any number of `-u NAME`, then any number of NAME=value; or, without env, any number of NAME=value. On the ran side only, `timeout N` may follow, N in ASCII decimal seconds and no other flag. An empty prefix is legal. NAME is [A-Z_][A-Z0-9_]*. A value is [A-Za-z0-9_./:,=@+-]*, also empty.
3. Anything else (quotes, $, backslash, ~, *, a lower-case name, env -i, another option, cd, bash, export) is not understood: asked_not_understood, or ran_not_understood; the asked side is looked at first.
4. A name twice in one prefix, set or unset, also an ignored one: not understood, as in 3.
5. Ignored names are taken out on both sides. The list is an input; in the closer it holds exactly PYTHONDONTWRITEBYTECODE.
6. Compare what is left. Asked and absent in the run: setting_missing. In the run and not asked: setting_extra. Same name with another value, or set against unset: setting_differs. NAME= is set, and differs from unset and from absent. If several apply: missing, then extra, then differs.
7. Otherwise: same. The order of settings never matters.
8. An asked test with a prefix that is not understood stays visible and holds its criterion. A segment that does not agree gives no targets; a harmless segment beside it lends it nothing.
9. A command is read once, left to right, respecting single quotes, double quotes and backslash escapes; && separates only outside quotes and unescaped. The WHOLE command is not understood when it holds, outside quotes: ; | || & (single) a newline, a redirection, ( ) { }, a backquote, or a here-document; when it holds $( or a backquote inside double quotes; when a quote is not closed; or when it ends in a backslash. Outside
   quotes the shell's blanks are space and tab: any other character Python takes for a blank (a no-break space, a
   carriage return and the like) is part of a word to the shell, so the WHOLE command is not understood; an asked
   command that holds one is not understood either. Every segment must be ONE simple external call. An earlier segment is TRUSTED in two cases only: (a) it is one test call whose prefix is understood by rules 2 to 4; (b) it is `cd` with one plain path and nothing else, treated as today, with no claim that two directories are the same. Every other earlier segment, known or unknown, makes all LATER test segments of that command not understood; earlier ones keep their own answer. Asked and ran side alike, asked looked at first.

Beyond the rules a command is also not understood when it holds an unquoted ``#`` that begins a comment, a ``$``
quote form or a backslash before a line end: what a shell runs then is not what is written.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from contextlib import suppress
from typing import NamedTuple

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_prefix import (
    compare,
    read_prefix,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_prefix import (
    EnumComparison,
    ModelPrefix,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumFalsifierKind,
    ModelCheckResult,
    ModelCriterionFalsifier,
    ModelTestTarget,
)

BEHAVIOR_PROOF_CLASS = "behavior"

_CRITERION_LINE = re.compile(
    r"^\s*[-*]\s*\[[ xX]\]\s*\**\s*(AC\d+)\b(?P<text>.*)$", re.MULTILINE
)
# A requirement that begins "integrated:", after its label's punctuation and any bold marks.
_INTEGRATED = re.compile(r"[\s*:.)\]\-\u2013\u2014]*integrated\**\s*:", re.IGNORECASE)
_MARKER = re.compile(r"(?is).*(?:\bfalsifier\s*:|\bfalsified by\b)")
_LINK = re.compile(r"\[([^\]]*)\]\(<?[^)]*>?\)")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!~|<>])")
# The head of a test command: pytest, alone or behind ``uv run`` and its options, or ``python -m``.
_HEAD = re.compile(
    r"^(?:uv run(?: (?:--frozen|--no-sync|--locked|--isolated|--all-extras)"
    r"| (?:--project|--extra|--group|--directory|--with|--python) [\w./-]+)* )?"
    r"(?:python3? -m )?pytest(?= |$)"
)
# Options that change what is printed or how the run is scheduled, never which tests run.
_PLAIN_FLAGS = frozenset(
    {
        "-q",
        "-v",
        "-vv",
        "-x",
        "-s",
        "-l",
        "--no-cov",
        "--showlocals",
        "--strict-markers",
        "--strict-config",
        "--no-header",
    }
)
_PRINTING_FLAG = re.compile(r"^(?:--tb=\w+|--color=\w+|--durations=\d+|-r[a-zA-Z]+)$")
_VALUE_FLAGS = frozenset({"-p", "-n"})
# The settings the closer does not compare: they change nothing about which tests run or how they are judged.
IGNORED_SETTINGS = frozenset({"PYTHONDONTWRITEBYTECODE"})
NO_TEST_COMMAND = "no_test_command"
# The one earlier step, beside an understood test call, after which a later test is still read.
_PLAIN_CD = re.compile(r"\s*cd[ \t]+[A-Za-z0-9_./][A-Za-z0-9_./-]*[ \t]*")
# A prefix that is written as settings, so a refusal can say that the settings are what was not read.
_LOOKS_LIKE_SETTINGS = re.compile(r"(?:(?:env|timeout)(?: |$)|[A-Za-z_][A-Za-z0-9_]*=)")
# Characters that, outside quotes, make one command more than one simple call.
_NOT_SIMPLE = frozenset(";|<>(){}`\n")
# What Python takes for a blank and a shell does not. A falsifier's joining keeps each as the one mark below, so that
# a command which holds one is refused and a sentence around the command reads as it did.
_NOT_A_SHELL_BLANK = re.compile(r"[^\S \t\n]")
_KEPT_BLANK = "\xa0"
_PATH = re.compile(r"^[A-Za-z0-9_./-]+(::[A-Za-z0-9_\[\]-]+)*$")
_REPOSITORY = r"(?:omni[a-z_]+|onex_change_control)"
# Statements about the named run itself. Each is matched at the start of what is left after the command.
_ABOUT_THE_RUN = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?:,|and|which)(?= |$)",
        r"(?:fails|failing|red)(?: today)? (?:at|on) (?:the )?(?:merge )?base",
        r"at the merge base fails and at the branch head passes",
        r"and (?:passes|green) (?:at|on) (?:the )?(?:branch )?(?:head|branch)",
        r"exits 0",
        r"passes",
        # "falsifier: <command> fails" at the end of the line names no further demand.
        r"(?:fails|failing|goes red|is red)$",
    )
)
_IN_REPOSITORY = re.compile(rf"in ({_REPOSITORY})(?![\w-])")
# "fails when <what breaks the test>": free words, admitted only while none asks for a reading of anything.
_FAILS_WHEN = re.compile(r"(?:fails|failing) (?:when|if) ", re.IGNORECASE)
_ASKS_FOR_A_READING = re.compile(
    r"\b(?:reads?|reading|read-?back|logs?|logged|ssh|kubectl|docker|psql|curl|gh|onex|temporal|ledger|lab|host|"
    r"live|dev|staging|prod|screenshot|receipt|comment|recorded|shows?|count|counted|run on|h\d{3})\b",
    re.IGNORECASE,
)


def _words(text: str) -> list[str] | None:
    try:
        return shlex.split(text)
    except ValueError:
        return None


def _clean(path: str) -> str:
    return path.removeprefix("./").rstrip("/")


def _is_path(token: str) -> bool:
    if not _PATH.match(token):
        return False
    bare = token.split("::", 1)[0]
    if bare.startswith("/") or ".." in bare.split("/"):
        return False
    return "/" in bare or bare.endswith(".py") or bare == "tests"


def _selection(tokens: Sequence[str]) -> tuple[tuple[ModelTestTarget, ...], int]:
    """The targets a pytest argument list names, and how many tokens were its arguments."""
    paths: list[str] = []
    keyword = marker = ""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        bare = token.rstrip(",")
        step = 1
        if bare in ("-k", "-m") and index + 1 < len(tokens):
            token = tokens[index + 1]
            if bare == "-k":
                keyword = token.rstrip(",")
            else:
                marker = token.rstrip(",")
            step = 2
        elif bare in _VALUE_FLAGS and index + 1 < len(tokens):
            token = tokens[index + 1]
            step = 2
        elif bare in _PLAIN_FLAGS or _PRINTING_FLAG.match(bare):
            pass
        elif _is_path(bare):
            paths.append(bare)
        else:
            break
        index += step
        if token.endswith(","):
            break
    targets = []
    for path in paths:
        file, _, node = path.partition("::")
        targets.append(
            ModelTestTarget(
                path=_clean(file), node=node, keyword=keyword, marker=marker
            )
        )
    return tuple(targets), index


def _rest_is_about_the_run(rest: str) -> tuple[bool, str]:
    """(admitted, repository named) for the words after the command."""
    repository = ""
    rest = rest.strip().rstrip(".").strip()
    while rest:
        named = _IN_REPOSITORY.match(rest)
        if named:
            repository = named.group(1)
            rest = rest[named.end() :].strip()
            continue
        when = _FAILS_WHEN.match(rest)
        if when:
            return not _ASKS_FOR_A_READING.search(rest[when.end() :]), repository
        for pattern in _ABOUT_THE_RUN:
            found = pattern.match(rest)
            if found:
                rest = rest[found.end() :].strip()
                break
        else:
            return False, repository
    return True, repository


# The wider set, tried only when the closed set above refuses, so a line read there is read the same way. These are
# the usual sentences of the ticket form: the run fails on the base, or without the change, and passes with it.
_SHA = r"(?:commit |head |tip )?[0-9a-f]{7,40}"
_BASE = (
    r"(?:the )?(?:(?:current |unfixed |unchanged )?(?:merge[- ]base(?: commit| tree)?|base(?: branch| tree| commit| head)?|origin/(?:dev|main)|dev(?: tip| head)?|main(?: tip| head)?|parent(?: commit)?|pre-(?:fix|change)(?: tree| code| commit)?|"
    r"code before (?:this|the) (?:change|fix)|tree before (?:this|the) (?:change|fix)|old code|unfixed (?:code|tree|head))|"
    + _SHA
    + r")(?: without (?:this|the) (?:change|fix))?"
)
_CHANGED_HEAD = r"(?:the )?(?:(?:pull request|pr|branch|fixed|changed|new|merged)(?: head| branch| tree| commit)?|change|fix|head|branch(?: head)?)"
_MORE = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"(?:and |it )?(?:must )?(?:fails?|failing|failed|red|is red|goes red|exits (?:non-?zero|1))(?: today)?(?: at| on| in| against| run at| with) {_BASE}(?![\w/-])",
        rf"(?:run )?(?:at|on) {_BASE} (?:fails|is red|exits non-?zero)(?![\w/-])",
        r"(?:fails?|failing|red)(?: today)? (?:without|before) (?:this|the) (?:change|fix)(?![\w/-])",
        rf"(?:and |but )?(?:passes|passing|pass|green|is green|exits 0|goes green)(?: at| on| with| after| in) {_CHANGED_HEAD}(?![\w/-])",
        r"(?:fails|failing|red) today(?![\w/-])",
        r"and(?= |$)",
        r"[;,]",
    )
)
_WHERE = re.compile(r"(?:where|because|since|as|which) ", re.IGNORECASE)
_RED_WHEN = re.compile(r"(?:is |goes |turns )?red (?:when|if) ", re.IGNORECASE)
_USUAL_REPOSITORY = re.compile(
    r"\(?in (?:the )?(omni[a-z_-]+|onex_change_control)(?: repository| repo)?\)?(?![\w-])",
    re.IGNORECASE,
)
_ASKS_MORE = re.compile(
    r"[;(]|\bincluding\b|\bplus\b|\balso\b|, with\b|\band\b(?! passes)", re.IGNORECASE
)


def _rest_in_the_usual_sentences(rest: str) -> tuple[bool, str]:
    """(admitted, repository named) for the words after the command."""
    repository = ""
    rest = rest.strip().rstrip(".").strip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1].strip().rstrip(".").strip()
    matched = 0
    while rest:
        named = _USUAL_REPOSITORY.match(rest)
        if named:
            repository = named.group(1)
            rest = rest[named.end() :].strip()
            continue
        free = None
        when = _FAILS_WHEN.match(rest)
        if when:
            free = rest[when.end() :]
        else:
            red_when = _RED_WHEN.match(rest)
            if red_when:
                free = rest[red_when.end() :]
            elif matched > 4:
                where = _WHERE.match(rest)
                if where:
                    free = rest[where.end() :]
        if free is not None:
            return (
                not _ASKS_FOR_A_READING.search(free) and not _ASKS_MORE.search(free),
                repository,
            )
        for pattern in _MORE:
            found = pattern.match(rest)
            if found:
                break
        else:
            for pattern in _ABOUT_THE_RUN:
                found = pattern.match(rest)
                if found:
                    break
            else:
                return False, repository
        matched += found.end()
        rest = rest[found.end() :].strip()
    return True, repository


def parse_falsifier(label: str, falsifier: str) -> ModelCriterionFalsifier:
    """Type one falsifier's text."""

    def undetermined(reason: str) -> ModelCriterionFalsifier:
        return ModelCriterionFalsifier(label=label, reason=reason)

    text = _ESCAPE.sub(r"\1", _LINK.sub(r"\1", falsifier))
    text = _NOT_A_SHELL_BLANK.sub(_KEPT_BLANK, text).replace("`", " ")
    text = " ".join(re.split(r"[ \t\n]+", text)).strip()
    start = _test_start(text, [0, *(i + 1 for i, c in enumerate(text) if c == " ")])
    if start is None:
        return undetermined("it does not begin with a test command")
    settings = text[:start]
    if _KEPT_BLANK in settings or read_prefix(settings, ran=False) is None:
        return undetermined(
            "the settings in front of its test command are not understood"
            if _LOOKS_LIKE_SETTINGS.match(settings)
            else "it does not begin with a test command"
        )
    text = text[start:]
    head = _HEAD.match(text)
    assert head is not None
    words = _words(text[head.end() :])
    if words is None:
        return undetermined("its quoting cannot be read")
    targets, used = _selection(words)
    if not targets:
        return undetermined("its test command names no test file or directory")
    if any(_KEPT_BLANK in word for word in words[:used]):
        return undetermined(
            "its test command holds a blank a shell does not read as one"
        )
    rest = " ".join(" ".join(words[used:]).split())
    admitted, repository = _rest_is_about_the_run(rest)
    if not admitted:
        admitted, repository = _rest_in_the_usual_sentences(rest)
    if not admitted:
        return undetermined("it also asks for something a test run does not show")
    return ModelCriterionFalsifier(
        label=label,
        kind=EnumFalsifierKind.TEST_RUN,
        targets=targets,
        repository=repository,
        settings=settings.strip(),
    )


def parse_falsifiers(description: str) -> tuple[ModelCriterionFalsifier, ...]:
    """The typed falsifier of each labelled criterion, read from its own checkbox line; the first line of a label wins."""
    found: dict[str, ModelCriterionFalsifier] = {}
    for line in _CRITERION_LINE.finditer(description or ""):
        label = line.group(1)
        if label in found:
            continue
        text = line.group("text")
        if _INTEGRATED.match(text):
            # Its tests do not count, whatever its falsifier says.
            found[label] = ModelCriterionFalsifier(
                label=label,
                kind=EnumFalsifierKind.LAB_READING,
                reason="an integrated requirement is answered only by a lab reading",
            )
            continue
        marker = _MARKER.match(text)
        found[label] = (
            ModelCriterionFalsifier(label=label, reason="it declares no falsifier")
            if marker is None
            else parse_falsifier(label, text[marker.end() :])
        )
    return tuple(found.values())


def _segments(command: str) -> list[tuple[str, list[int]]] | None:
    """The ``&&`` segments of a command, each with where its unquoted words begin, or None (rule 9)."""
    command = command.strip(" \t\n")
    found: list[tuple[str, list[int]]] = []
    begin = index = 0
    starts: list[int] = []
    quote = ""
    new_word = True
    while index < len(command):
        char = command[index]
        pair = command[index : index + 2]
        if pair == "\\\n":
            return None
        if quote:
            if char == quote:
                quote = ""
            elif quote == '"':
                if char == "`" or pair == "$(":
                    return None
                if char == "\\":
                    index += 1
            index += 1
            continue
        if pair == "&&":
            found.append((command[begin:index], starts))
            begin = index = index + 2
            starts, new_word = [], True
            continue
        if char in " \t":
            new_word = True
            index += 1
            continue
        # The shell's blanks are taken above, so a blank left here is one only Python knows.
        if char in _NOT_SIMPLE or char.isspace() or char == "&" or pair in ("$'", '$"'):
            return None
        if new_word:
            if char == "#":
                return None
            starts.append(index - begin)
            new_word = False
        if char == "\\":
            if index + 1 == len(command) or command[index + 1] == "\n":
                return None
            index += 1
        elif char in "'\"":
            quote = char
        index += 1
    if quote:
        return None
    found.append((command[begin:], starts))
    if len(found) > 1 and any(not segment.strip() for segment, _ in found):
        return None
    return found


def _test_start(segment: str, starts: Sequence[int]) -> int | None:
    """Where the test command of a segment begins, or None when it holds none."""
    if _PLAIN_CD.fullmatch(segment):
        return None
    return next((i for i in starts if _HEAD.match(segment[i:])), None)


class _Segment(NamedTuple):
    tests: bool
    settings: ModelPrefix | None
    targets: tuple[ModelTestTarget, ...]


def _targets_of(test_command: str) -> tuple[ModelTestTarget, ...]:
    head = _HEAD.match(test_command)
    arguments = _words(test_command[head.end() :]) if head else None
    if arguments is None:
        return ()
    targets, used = _selection(arguments)
    return targets if used == len(arguments) else ()


def _ran(command: str) -> list[_Segment] | None:
    """What each segment of a command that ran is known to be, or None when the whole is not understood."""
    segments = _segments(command)
    if segments is None:
        return None
    found: list[_Segment] = []
    held = False
    for segment, starts in segments:
        start = _test_start(segment, starts)
        if start is None:
            found.append(_Segment(False, None, ()))
            held = held or not _PLAIN_CD.fullmatch(segment)
            continue
        settings = None
        if not held:
            with suppress(ValueError):  # a time limit too long to be read as a number
                settings = read_prefix(segment[:start], ran=True)
        found.append(_Segment(True, settings, _targets_of(segment[start:])))
        held = settings is None
    return found


def _asked_settings(command: str) -> ModelPrefix | None:
    """The settings an asked command puts in front of its test, or None when they are not understood."""
    held = False
    for segment, starts in _segments(command) or []:
        start = _test_start(segment, starts)
        if start is None:
            held = held or not _PLAIN_CD.fullmatch(segment)
            continue
        return None if held else read_prefix(segment[:start], ran=False)
    return None


def judge_wrapping(asked: str, ran: str, ignored: frozenset[str]) -> tuple[str, ...]:
    """One answer for each segment of the ran command, saying why it does or does not stand for the asked one."""
    wanted = _asked_settings(asked)
    segments = _ran(ran)
    if segments is None:
        return (compare(wanted, None, ignored).value,)
    return tuple(
        compare(wanted, segment.settings, ignored).value
        if segment.tests
        else NO_TEST_COMMAND
        for segment in segments
    )


def command_targets(command: str) -> tuple[ModelTestTarget, ...]:
    """What a passing check's command is known to have run.

    Only a test command that decides the exit status counts: alone, or joined to other commands by ``&&``, with
    settings that are understood. A segment with an option that may narrow the run counts for nothing.
    """
    return tuple(
        target
        for segment in _ran(command) or []
        if segment.settings is not None
        for target in segment.targets
    )


def _targets_run_as_asked(
    command: str, asked: ModelPrefix | None
) -> tuple[ModelTestTarget, ...]:
    return tuple(
        target
        for segment in _ran(command) or []
        if segment.tests
        and compare(asked, segment.settings, IGNORED_SETTINGS) is EnumComparison.SAME
        for target in segment.targets
    )


def _covers(ran: ModelTestTarget, asked: ModelTestTarget) -> bool:
    return (
        (ran.path == asked.path or asked.path.startswith(f"{ran.path}/"))
        and ran.node in ("", asked.node)
        and ran.keyword in ("", asked.keyword)
        and ran.marker in ("", asked.marker)
    )


def answering_checks(
    falsifier: ModelCriterionFalsifier, checks: Sequence[ModelCheckResult]
) -> tuple[str, ...] | None:
    """The ids of the passing bound checks that answer the falsifier, or None when the closer cannot tell."""
    if falsifier.kind is not EnumFalsifierKind.TEST_RUN or not falsifier.targets:
        return None
    asked_settings = read_prefix(falsifier.settings, ran=False)
    ran = [
        (check.evidence_id, target)
        for check in checks
        if check.status is EnumCheckStatus.PASS
        and check.proof_class == BEHAVIOR_PROOF_CLASS
        and falsifier.label in check.binds
        and (not falsifier.repository or falsifier.repository in check.repositories)
        for command in check.test_commands
        for target in _targets_run_as_asked(command, asked_settings)
    ]
    ids: list[str] = []
    for asked in falsifier.targets:
        answer = next((i for i, target in ran if _covers(target, asked)), None)
        if answer is None:
            return None
        if answer not in ids:
            ids.append(answer)
    return tuple(ids)


def describe_targets(targets: Sequence[ModelTestTarget]) -> str:
    return ", ".join(
        t.path
        + (f"::{t.node}" if t.node else "")
        + (f" -k {t.keyword}" if t.keyword else "")
        + (f" -m {t.marker}" if t.marker else "")
        for t in targets
    )


__all__ = [
    "answering_checks",
    "command_targets",
    "compare",
    "describe_targets",
    "judge_wrapping",
    "parse_falsifier",
    "parse_falsifiers",
    "read_prefix",
]
