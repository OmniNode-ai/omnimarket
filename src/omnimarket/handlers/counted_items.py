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
length has to equal the stated number exactly. A list it cannot read
unambiguously proves nothing, so the number stays ungrounded: a sentence that
names two plural nouns, a list of examples or with an open tail, a series whose
items are clauses, or two lists of one noun with different lengths.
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


def _found(pattern: str, text: str) -> bool:
    return _compiled(pattern).search(text) is not None


def _counted_noun(answer: str, end: int, policy: ModelCountedItemsPolicy) -> str | None:
    """The noun a number counts: the first plural of the phrase it opens.

    "4% of lanes" and "4 percent more across lanes" count a unit, not lanes, so
    the number has to be followed by the noun and nothing but its modifiers.
    """
    rest = answer[end:]
    if not rest[:1].isspace():
        return None
    stop = _PHRASE_END_RE.search(rest)
    phrase = rest[: stop.start()] if stop else rest
    for word in _WORD_RE.findall(phrase)[: policy.noun_window_words]:
        if _found(policy.phrase_break_pattern, word):
            return None
        singular = _singular(word)
        if singular is not None:
            return singular
    return None


def _is_one(item: str, noun: str) -> bool:
    """Whether one list item is a ``noun``: it ends with it ("a read-only judge lane").

    "the server logs" ends in logs, so it is a log and not a server.
    """
    words = _WORD_RE.findall(_PARENTHESES_RE.sub("", item))
    return bool(words) and noun in (words[-1].lower(), _singular(words[-1]))


def _announces(lead: str, noun: str, policy: ModelCountedItemsPolicy) -> bool:
    """Whether ``lead`` says the list after it is a whole list of ``noun``.

    The plural only, and the only plural: in "compose lanes on a lab host: ..."
    the list is of lanes, but "tickets for several teams: ..." could list either.
    """
    plurals = {_singular(word) for word in _WORD_RE.findall(lead)} - {None}
    return plurals == {noun} and not _found(policy.partial_list_pattern, lead)


def _series(text: str, policy: ModelCountedItemsPolicy) -> list[str] | None:
    """The items of one "a, b, and c" series, or None when it is not plainly one.

    A series ends at its conjunction, so a comma after it, two conjunctions in
    the last item, or a conjunction inside an earlier item of a series written
    without the final comma leaves the length open. So does an open tail ("and
    others"), and an item that is a clause is a sentence, not a list. Open is
    not a count.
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
    head = last[: joint.start()].strip()
    tail = last[joint.end() :].strip()
    if not tail or _found(policy.open_tail_pattern, tail):
        return None
    if head and any(_CONJUNCTION_RE.search(part) for part in earlier):
        return None
    items = [*earlier, head, tail] if head else [*earlier, tail]
    if len(items) < policy.min_series_items:
        return None
    if any(_found(policy.clause_pattern, item) for item in items):
        return None
    return items


def _bullet_lists(source: str) -> Iterator[tuple[str, list[str]]]:
    """Each bullet list with the line that introduces it, outer items only.

    A blank line or an indented line inside the list does not end it.
    """
    lead = ""
    found: list[tuple[int, str]] = []

    def _outer() -> list[str]:
        indent = min(depth for depth, _ in found)
        return [item for depth, item in found if depth == indent]

    for line in source.splitlines():
        bullet = _BULLET_RE.match(line)
        if bullet:
            depth = len(line) - len(line.lstrip())
            found.append((depth, bullet.group("item")))
        elif line.strip() and not (found and line[:1].isspace()):
            if found:
                yield lead, _outer()
                found = []
            lead = line
    if found:
        yield lead, _outer()


def _introduced(
    clause: str, noun: str, policy: ModelCountedItemsPolicy
) -> Iterator[list[str] | None]:
    """What follows each introducer that announces a list of ``noun``.

    Items that each end with the noun are a list of it wherever the introducer
    sits. Otherwise the noun may sit a few words before a colon ("lanes on a lab
    host:"), but before a verb it has to be the subject right before it, and each
    item has to be a phrase: "servers are slow, expensive, and old" describes
    the servers.
    """
    for opened in _compiled(policy.introducer_pattern).finditer(clause):
        lead = clause[: opened.start()]
        if not _announces(lead, noun, policy):
            continue
        if not clause[opened.end() :].strip():
            continue  # the list, if any, is the bullets below: _bullet_lists reads it
        words = _WORD_RE.findall(lead)
        after = next(
            i for i, word in enumerate(reversed(words)) if _singular(word) == noun
        )
        listed = _series(clause[opened.end() :], policy)
        if listed is not None and all(_is_one(item, noun) for item in listed):
            yield listed  # every item is one, however far back the noun sits
        elif opened.group(0) == ":":
            gap = words[len(words) - after :]
            if len(gap) <= policy.noun_window_words and not _found(
                policy.clause_pattern, " ".join(gap)
            ):
                yield listed
        elif (
            after == 0
            and listed is not None
            and all(len(_WORD_RE.findall(item)) > 1 for item in listed)
        ):
            yield listed


def _list_lengths(
    source: str, noun: str, policy: ModelCountedItemsPolicy
) -> Iterator[int]:
    """The length of every list in the input that is a list of ``noun``.

    Zero stands for a list announced as one of ``noun`` whose length cannot be
    read, so no other list of that noun can speak for it.
    """

    def _each_is_one(items: list[str]) -> bool:
        return all(_is_one(item, noun) for item in items)

    for lead, items in _bullet_lists(source):
        if _found(policy.open_tail_pattern, items[-1]) or _found(
            policy.partial_list_pattern, lead
        ):
            continue
        if _announces(lead, noun, policy) or _each_is_one(items):
            yield len(items)

    for clause in _CLAUSE_RE.split(source):
        whole = _series(clause, policy)
        if (
            whole is not None
            and _each_is_one(whole)
            and not _found(policy.partial_list_pattern, clause)
        ):
            yield len(whole)
        for listed in _introduced(clause, noun, policy):
            yield len(listed) if listed is not None else 0


def _lists(source: str, policy: ModelCountedItemsPolicy) -> Iterator[list[str]]:
    """Every list in the input, whatever it is a list of."""
    for _, items in _bullet_lists(source):
        yield items
    for clause in _CLAUSE_RE.split(source):
        for opened in _compiled(policy.introducer_pattern).finditer(clause):
            listed = _series(clause[opened.end() :], policy)
            if listed is not None:
                yield listed


def _shown_items(
    answer: str, end: int, policy: ModelCountedItemsPolicy
) -> list[str] | None:
    """The items the answer itself lists for a count, in brackets or after a colon.

    Only the counted phrase may stand between the number and its list, so a list
    of something else later in the sentence is not this number's list.
    """
    sentence = _CLAUSE_RE.split(answer[end:], maxsplit=1)[0]
    bracket = _BRACKET_RE.search(sentence)
    opened = bracket or _compiled(policy.introducer_pattern).search(sentence)
    if opened is None:
        return None
    gap = sentence[: opened.start()]
    if (
        not gap[:1].isspace()
        or re.search(r"[^\w\s'-]|\d", gap)
        or len(_WORD_RE.findall(gap)) > policy.noun_window_words
        or _found(policy.phrase_break_pattern, gap)
    ):
        return None
    listed = bracket.group("inside") if bracket else sentence[opened.end() :]
    return _series(listed, policy)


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
    shown = _shown_items(answer, end, policy)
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
    noun = _counted_noun(answer, end, policy)
    if noun is not None and set(_list_lengths(source, noun, policy)) == {value}:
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
