# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Type a criterion's falsifier and say whether a passing check answers it. No model reads either.

A falsifier is a test run only when the whole of it is one test command that names what it runs, followed by nothing
but a closed set of statements about that same run (where it runs, that it fails on the base or when something is
broken). Anything else is undetermined, because the closer cannot tell which check would answer it, and an
undetermined falsifier leaves its criterion open.

A check answers a test falsifier only when it passed, dod_verify classed it as behaviour-proving, and the commands it
ran cover every target the falsifier names: the same path or a directory above it, with no narrower ``-k``, ``-m`` or
node selection.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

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
# What may stand in front of the test command inside a check: environment assignments and a time limit.
_PREFIX = re.compile(r"^(?:[A-Z_][A-Z0-9_]*=\S* +)*(?:timeout \d+ +)?")
# Shell joins that can hide a failing exit status, so a pass of the command says nothing about the tests.
_HIDES_A_FAILURE = re.compile(r"[;|\n]|(?<![&>])&(?![&\d])")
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
    text = " ".join(text.replace("`", " ").split())
    head = _HEAD.match(text)
    if head is None:
        return undetermined("it does not begin with a test command")
    words = _words(text[head.end() :])
    if words is None:
        return undetermined("its quoting cannot be read")
    targets, used = _selection(words)
    if not targets:
        return undetermined("its test command names no test file or directory")
    rest = " ".join(words[used:])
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


def command_targets(command: str) -> tuple[ModelTestTarget, ...]:
    """What a passing check's command is known to have run.

    Only a test command that decides the exit status counts: alone, or joined to other commands by ``&&``. A segment
    with an option that may narrow the run counts for nothing.
    """
    command = command.replace("2>&1", " ").strip()
    if _HIDES_A_FAILURE.search(command):
        return ()
    found: list[ModelTestTarget] = []
    for segment in command.split("&&"):
        segment = _PREFIX.sub("", segment.strip())
        head = _HEAD.match(segment)
        arguments = _words(segment[head.end() :]) if head else None
        if arguments is None:
            continue
        targets, used = _selection(arguments)
        if used == len(arguments):
            found.extend(targets)
    return tuple(found)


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
    ran = [
        (check.evidence_id, target)
        for check in checks
        if check.status is EnumCheckStatus.PASS
        and check.proof_class == BEHAVIOR_PROOF_CLASS
        and falsifier.label in check.binds
        and (not falsifier.repository or falsifier.repository in check.repositories)
        for command in check.test_commands
        for target in command_targets(command)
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
    "describe_targets",
    "parse_falsifier",
    "parse_falsifiers",
]
