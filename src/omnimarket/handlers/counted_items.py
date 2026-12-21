# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Does the input itself prove a count the answer states?

``numbers_grounded`` refuses a number the input does not hold. An input that
lists "a development lane, a stability lane, a judge lane, and a collaborator
lane" holds the number four, without writing it, and an answer that says "four
lanes" states a fact of that input. This module reads the input's own list and
counts it.

It proves a count, it never assumes one. The list has to be about the noun the
answer counts, or be repeated item by item in the answer next to the number. Its
length has to equal the stated number exactly, and a list it cannot read
unambiguously proves nothing, so the number stays ungrounded.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import lru_cache

from omnimarket.inference.request_instruction import instruction_text
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_numeric_grounding import (
    ModelCountedItemsPolicy,
    ModelNumericGroundingPolicy,
)

_WORD_RE = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")
_PHRASE_END_RE = re.compile(r"[,.;:()\[\]\n]|\s[-\u2013\u2014]\s")
_PARENTHESES_RE = re.compile(r"\([^()]*\)")
_CLAUSE_RE = re.compile(r"(?<=[.!?;])\s+|\n+")
_BULLET_RE = re.compile(r"^\s*(?:[-*+\u2022]|\d+[.)])\s+(?P<item>\S.*)$")
_CONJUNCTION_RE = re.compile(r"\b(?:and|or)\b", re.IGNORECASE)
_BRACKET_RE = re.compile(r"\((?P<inside>[^()]*)\)")
_ARTICLES = frozenset({"a", "an", "the"})


@lru_cache(maxsize=64)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def _singular(word: str) -> str | None:
    """The singular of a plural noun, or None for a word that is not a plural."""
    lowered = word.lower()
    if len(lowered) < 4 or not lowered.endswith("s") or lowered.endswith("ss"):
        return None
    if lowered.endswith("ies"):
        return f"{lowered[:-3]}y"
    if lowered.endswith(("ches", "shes", "xes", "sses")):
        return lowered[:-2]
    return lowered[:-1]


def _counted_noun(answer: str, end: int, window: int) -> str | None:
    """The noun a number counts: the first plural of the phrase it opens."""
    rest = answer[end:]
    stop = _PHRASE_END_RE.search(rest)
    phrase = rest[: stop.start()] if stop else rest
    for word in _WORD_RE.findall(phrase)[:window]:
        singular = _singular(word)
        if singular is not None:
            return singular
    return None


def _is_one(item: str, noun: str) -> bool:
    """Whether one list item is a ``noun``: "a read-only judge lane"."""
    return any(noun in (w.lower(), _singular(w)) for w in _WORD_RE.findall(item))


def _announced(text: str, noun: str) -> int | None:
    """Where ``text`` names several of ``noun``, so a list after it is of them.

    The plural only: in "compose lanes on a lab host: ..." the list is of lanes,
    and one host is not a list of hosts.
    """
    for match in _WORD_RE.finditer(text):
        if _singular(match.group(0)) == noun:
            return match.end()
    return None


def _series(text: str) -> list[str] | None:
    """The items of one "a, b, and c" series, or None when it is not plainly one.

    A series ends at its conjunction, so a comma after it, two conjunctions in
    the last item, or a conjunction inside an earlier item of a series written
    without the final comma leaves the length open. Open is not a count.
    """
    parts = [part.strip() for part in _PARENTHESES_RE.sub("", text).split(",")]
    parts[-1] = parts[-1].rstrip(" .!?;")
    if not all(parts):
        return None
    *earlier, last = parts
    joints = list(_CONJUNCTION_RE.finditer(last))
    if len(joints) != 1:
        return None
    joint = joints[0]
    tail = last[joint.end() :].strip()
    if not tail:
        return None
    if joint.start() == 0:
        return [*earlier, tail] if earlier else None
    if any(_CONJUNCTION_RE.search(part) for part in earlier):
        return None
    return [*earlier, last[: joint.start()].strip(), tail]


def _bullet_lists(source: str) -> Iterator[tuple[str, list[str]]]:
    """Each run of bullets with the line that introduces it."""
    lead = ""
    items: list[str] = []
    for line in [*source.splitlines(), ""]:
        bullet = _BULLET_RE.match(line)
        if bullet:
            items.append(bullet.group("item"))
            continue
        if items:
            yield lead, items
            items = []
        if line.strip():
            lead = line


def _list_lengths(
    source: str, noun: str, policy: ModelCountedItemsPolicy
) -> Iterator[int]:
    """The length of every list in the input that is a list of ``noun``."""

    def _each_is_one(items: list[str]) -> bool:
        return all(_is_one(item, noun) for item in items)

    for lead, items in _bullet_lists(source):
        if _announced(lead, noun) is not None or _each_is_one(items):
            yield len(items)

    introducer = _compiled(policy.introducer_pattern)
    for clause in _CLAUSE_RE.split(source):
        whole = _series(clause)
        if whole is not None and _each_is_one(whole):
            yield len(whole)
        named = _announced(clause, noun)
        if named is None:
            continue
        opened = introducer.search(clause, named)
        listed = _series(clause[opened.end() :]) if opened else None
        if listed is not None:
            yield len(listed)


def _lists(source: str, policy: ModelCountedItemsPolicy) -> Iterator[list[str]]:
    """Every list in the input, whatever it is a list of."""
    for _, items in _bullet_lists(source):
        yield items
    for clause in _CLAUSE_RE.split(source):
        for opened in _compiled(policy.introducer_pattern).finditer(clause):
            listed = _series(clause[opened.end() :])
            if listed is not None:
                yield listed


def _shown_items(answer: str, end: int, introducer: str) -> list[str] | None:
    """The items the answer itself lists for a count, in brackets or after a colon."""
    sentence = _CLAUSE_RE.split(answer[end:], maxsplit=1)[0]
    bracket = _BRACKET_RE.search(sentence)
    if bracket is not None:
        return _series(bracket.group("inside"))
    opened = _compiled(introducer).search(sentence)
    return _series(sentence[opened.end() :]) if opened else None


def _words(item: str) -> set[str]:
    return {word.lower() for word in _WORD_RE.findall(item)}


def _shows_a_source_list(
    source: str, answer: str, end: int, value: int, policy: ModelCountedItemsPolicy
) -> bool:
    """Whether the answer lists what it counts, and that list is one of the input's.

    "four components (a mutable development lane, ...)" gives the lanes another
    name, so the noun proves nothing. The items do: every one of them has to be
    the item at the same place of one input list of exactly that length.
    """
    shown = _shown_items(answer, end, policy.introducer_pattern)
    if shown is None or len(shown) != value:
        return False
    return any(
        len(items) == value
        and all(
            _words(mine) - _ARTICLES and _words(mine) - _ARTICLES <= _words(theirs)
            for mine, theirs in zip(shown, items, strict=True)
        )
        for items in _lists(source, policy)
    )


def count_is_listed_in(
    source: str,
    *,
    answer: str,
    end: int,
    value: int,
    policy: ModelCountedItemsPolicy,
) -> bool:
    """Whether the input lists exactly ``value`` of what the answer counts.

    ``end`` is where the number ends in ``answer``. A request that restricts
    the answer to the numbers it gives, or forbids counting, is obeyed: under
    it a derived count is refused even when it is right.
    """
    if not policy.min_items <= value <= policy.max_items:
        return False
    request = instruction_text(source)
    if any(_compiled(p).search(request) for p in policy.request_forbids_patterns):
        return False
    noun = _counted_noun(answer, end, policy.noun_window_words)
    if noun is not None and value in _list_lengths(source, noun, policy):
        return True
    return _shows_a_source_list(source, answer, end, value, policy)


def is_accounted_for(
    value: str,
    source: str,
    answer: str,
    end: int,
    policy: ModelNumericGroundingPolicy,
) -> bool:
    """Whether a number the source does not state is still an honest claim.

    It is when the answer marks it as derived or unverified right after it, or
    when it is the length of the source's own list of the thing counted.
    """
    window = answer[end : end + policy.unverified_window]
    if any(_compiled(marker).search(window) for marker in policy.unverified_markers):
        return True
    return value.isdigit() and count_is_listed_in(
        source, answer=answer, end=end, value=int(value), policy=policy.counted_items
    )


__all__: list[str] = ["count_is_listed_in", "is_accounted_for"]
