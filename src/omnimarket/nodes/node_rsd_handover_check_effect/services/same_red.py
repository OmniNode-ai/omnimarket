# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a red of the head is the same red as the one on the merge base (OMN-28559).

The rule. Same means: the runs of both sides finished, and the class that was raised, the place
of the assertion (the function and its source text, never the line number) and the message are
there on both sides and equal once only the known incidental parts are taken out: memory
addresses written ``at 0x...``, temporary folders, measured durations and process numbers.
Where two runs of one side differ, only that part of the text which changed between them is
excused. Anything that is missing makes the answer unknown, never inherited.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum
from typing import NamedTuple

# What names a run and never what a test found.
_INCIDENTAL = (
    (re.compile(r"\bat 0x[0-9a-fA-F]+"), "at <address>"),
    (re.compile(r"(?:/[^\s'\"/]+)+/pytest-of-[^\s'\"/]+/pytest-\d+"), "<tmp>"),
    (re.compile(r"(?:/[^\s'\"/]+)+/tmp[a-z0-9_]{8}(?![A-Za-z0-9_])"), "<tmp>"),
    (re.compile(r"\b\d+\.\d+ ?(?:ms|s|seconds?)\b"), "<time>"),
    (re.compile(r"\b(pid|PID|[Pp]rocess)([ =:#]{1,3})\d+\b"), r"\1\2<pid>"),
)
# A word of a failure's text and the separators before it.
_WORD = re.compile(r"""([\s()\[\]{}<>'",=]*)([^\s()\[\]{}<>'",=]*)""")
# What a runner writes where it left a part of a text out.
_CUT = "Full output truncated"


class FailureRead(NamedTuple):
    """What one finished run said of one failing test; a run that did not finish gives none."""

    raised: str
    message: str


class EnumSameRed(StrEnum):
    SAME = "same"
    NEW = "new"
    UNKNOWN = "unknown"
    RERUN = "rerun"


def drop_incidental(text: str) -> str:
    """The text without the parts that only name the run."""
    for pattern, stands_for in _INCIDENTAL:
        text = pattern.sub(stands_for, text)
    return text


@dataclass
class _Unit:
    """One word with its separators, how often it repeats, and what a second run changed."""

    word: tuple[str, str]
    count: int = 1
    varies: bool = False
    count_varies: bool = False


def _units(message: str) -> list[_Unit]:
    units: list[_Unit] = []
    for word in _WORD.findall(drop_incidental(message)):
        if units and units[-1].word == word:
            units[-1].count += 1
        else:
            units.append(_Unit(word))
    return units


def _matched(
    first: list[_Unit], second: list[_Unit]
) -> SequenceMatcher[tuple[str, str]]:
    return SequenceMatcher(
        None, [u.word for u in first], [u.word for u in second], autojunk=False
    )


def _of_one_side(message: str, again: str) -> tuple[list[_Unit], set[int]]:
    """A side's first text, marked where its second run differs, and where that one added."""
    first, second = _units(message), _units(again)
    gaps: set[int] = set()
    for tag, a1, a2, b1, _ in _matched(first, second).get_opcodes():
        if tag == "equal":
            for offset in range(a2 - a1):
                if first[a1 + offset].count != second[b1 + offset].count:
                    first[a1 + offset].count_varies = True
        else:
            for unit in first[a1:a2]:
                unit.varies = True
            if tag != "delete":
                gaps.add(a1)
    return first, gaps


def _differ_only_by_the_run(
    head: list[_Unit], head_gaps: set[int], base: list[_Unit], base_gaps: set[int]
) -> bool:
    """Whether every part the two sides differ in is one a side's own second run changed."""
    for tag, a1, a2, b1, b2 in _matched(head, base).get_opcodes():
        here, there = head[a1:a2], base[b1:b2]
        head_all = all(unit.varies for unit in here)
        base_all = all(unit.varies for unit in there)
        if tag == "equal":
            excused = all(
                h.count == b.count
                or h.varies
                or h.count_varies
                or b.varies
                or b.count_varies
                for h, b in zip(here, there, strict=True)
            )
        elif tag == "replace":
            excused = (head_all and base_all) or (
                (head_all or base_all) and len(here) == len(there)
            )
        elif tag == "delete":
            excused = head_all or b1 in base_gaps
        else:
            excused = base_all or a1 in head_gaps
        if not excused:
            return False
    return True


def judge_same_red(
    head: FailureRead | None,
    base: FailureRead | None,
    head_again: FailureRead | None = None,
    base_again: FailureRead | None = None,
    *,
    repeated: bool = False,
) -> EnumSameRed:
    """Whether the head's red is the merge base's red."""
    if head is None or base is None:
        return EnumSameRed.UNKNOWN
    if not head.message.strip() or not base.message.strip():
        return EnumSameRed.UNKNOWN
    if not head.raised.strip() or not base.raised.strip():
        return EnumSameRed.UNKNOWN
    if _CUT in head.message or _CUT in base.message:
        return EnumSameRed.UNKNOWN
    if drop_incidental(head.raised) != drop_incidental(base.raised):
        return EnumSameRed.NEW
    if drop_incidental(head.message) == drop_incidental(base.message):
        return EnumSameRed.SAME
    if not repeated:
        return EnumSameRed.RERUN
    if head_again is None or base_again is None:
        return EnumSameRed.UNKNOWN
    if drop_incidental(head_again.raised) != drop_incidental(head.raised):
        return EnumSameRed.UNKNOWN
    if drop_incidental(base_again.raised) != drop_incidental(base.raised):
        return EnumSameRed.UNKNOWN
    for again in (head_again, base_again):
        if not again.message.strip() or _CUT in again.message:
            return EnumSameRed.UNKNOWN
    head_units, head_gaps = _of_one_side(head.message, head_again.message)
    base_units, base_gaps = _of_one_side(base.message, base_again.message)
    if _differ_only_by_the_run(head_units, head_gaps, base_units, base_gaps):
        return EnumSameRed.SAME
    return EnumSameRed.NEW
