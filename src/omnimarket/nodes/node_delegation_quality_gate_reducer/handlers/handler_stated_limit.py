# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the length limit a request states for the whole answer."""

from __future__ import annotations

import re
from bisect import bisect_right
from functools import lru_cache

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.prose_sentence_count import (
    SENTENCE_LIMIT_WORDS,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_stated_limit import (
    ModelStatedLimitRequest,
    ModelStatedLimits,
)

# OMN-17427: the word limit a summarization prompt states ("in at most 80
# words"). Two delegation trials on 2026-10-18 found the gate accepting
# answers over a stated limit: 12 of 29 summaries asked for at most 80 words
# were longer, and every one was accepted. A per-sentence ceiling ("at most 20
# words per sentence") is a different rule and is not read as a total.
_WORD_LIMIT_RE = re.compile(
    r"\b(?:at\s+most|no\s+more\s+than)\s+(\d+|" + "|".join(SENTENCE_LIMIT_WORDS) + r")"
    r"\s+words?\b(?!\s+(?:per|a|each|every)\b)",
    re.IGNORECASE,
)


_SENTENCE_LIMIT_RE = re.compile(
    r"\b(?:at\s+most|no\s+more\s+than)\s+(\d+|" + "|".join(SENTENCE_LIMIT_WORDS) + r")"
    r"\s+sentences?\b(?!\s+(?:per|a|each|every|apiece)\b)",
    re.IGNORECASE,
)


# OMN-28294: a count asked for as "in N sentences" or "exactly N sentences". It
# is held as a ceiling. A count per item ("in one sentence each", "explain each
# tier in one sentence") is not a total and is not read.
_SENTENCE_COUNT_RE = re.compile(
    r"\b(?:in\s+exactly|exactly|in)\s+(\d+|" + "|".join(SENTENCE_LIMIT_WORDS) + r")"
    r"\s+sentences?\b(?!\s+(?:per|a|each|every|apiece)\b)",
    re.IGNORECASE,
)
_PER_ITEM_RE = re.compile(r"\b(?:each|every)\b", re.IGNORECASE)
_SENTENCE_END_RE = re.compile(r"[.!?]\s|\n")
# A limit on a line that opens a numbered part ("Part 2: one paragraph of at most
# 90 words") holds that part. Run e8069e0e lost four whole answers to it.
_PART_LABEL_RE = re.compile(
    r"\b(?:part|section)\s+(?:\d+|[a-z]|"
    + "|".join(SENTENCE_LIMIT_WORDS)
    + r")\s*[:.)]",
    re.IGNORECASE,
)


def _holds_one_part(prompt: str, position: int) -> bool:
    """Whether the text before ``position`` on its line labels a numbered part."""
    line = prompt[prompt.rfind("\n", 0, position) + 1 : position]
    return _PART_LABEL_RE.search(line) is not None


# OMN-18925: a count is a limit only where the request asks the answer for it.
# One that stands in the material the prompt hands over is a fact about that
# material. In run ebdfc410 the words "ground in one sentence", standing in the
# facts, set a one sentence limit.
_QUOTED_RE = re.compile(r'```.*?```|`[^`\n]*`|"[^"\n]*"|“[^”\n]*”', re.DOTALL)
_MATERIAL_NAMES = (
    r"(?:facts?(?:[ \t]+table)?|material|context|input|data|notes?|logs?"
    r"|transcript|source|document)\b"
)
_MATERIAL_HEADER_RE = re.compile(
    rf"(?:^|(?<=[.!?] ))[ \t]*(?:#{{1,6}}[ \t]*{_MATERIAL_NAMES}"
    rf"|(?:\*\*)?(?:the[ \t]+)?{_MATERIAL_NAMES}[^\n:.!?]{{0,40}}:)",
    re.IGNORECASE | re.MULTILINE,
)
_LINE_MARK_RE = re.compile(r"^\s*(?:[-*+•|>]|\d+[.)])\s*")
_ASK_RE = re.compile(
    r"^(?:(?:please|then|and|also|now)\b[\s,]*)*"
    r"(?:write|summari[sz]e|answer|reply|respond|explain|describe|give|provide|keep"
    r"|use|limit|return|state|list|classify|rewrite|draft|produce|compose|tell"
    r"|define|report|say|make|condense|stay|hold|be|do not|don't"
    r"|(?:can|could|would|will) you|(?:i|we) (?:need|want|would like)"
    r"|(?:length|limit|format)\s*:"
    r"|(?:the )?(?:answer|reply|response|summary|output) (?:must|should))\b"
    r"|\byour (?:answer|reply|response|summary|output)\b",
    re.IGNORECASE,
)


# The sentence leading to a count is read this far back, so a prompt that holds
# thousands of counts is read in linear time.
_LEAD_CHARS = 2000


def _lead(prompt: str, position: int) -> str:
    """The text of the sentence that leads to ``position``."""
    window = prompt[max(0, position - _LEAD_CHARS) : position]
    return _SENTENCE_END_RE.split(window)[-1]


@lru_cache(maxsize=8)
def _material_marks(prompt: str) -> tuple[tuple[tuple[int, int], ...], int | None]:
    """The quoted spans of a prompt and where its first material header ends."""
    quoted = tuple(match.span() for match in _QUOTED_RE.finditer(prompt))
    header = _MATERIAL_HEADER_RE.search(prompt)
    return quoted, header.end() if header else None


def _stands_in_material(prompt: str, position: int) -> bool:
    """Whether the count at ``position`` stands in material, not in an ask."""
    quoted, header_end = _material_marks(prompt)
    index = bisect_right(quoted, (position, len(prompt))) - 1
    if index >= 0 and position < quoted[index][1]:
        return True
    lead = _lead(prompt, position)
    listed = _LINE_MARK_RE.match(lead) is not None
    said = _LINE_MARK_RE.sub("", lead).strip()
    if _ASK_RE.search(said) is not None:
        return False
    if header_end is not None and header_end <= position:
        # A line that opens with the count itself asks for it; a list item there
        # is one of the facts.
        return listed or said != ""
    # With no header, a list item that words the count into a statement
    # ("- the ground in one sentence") describes that item.
    return listed and said != "" and not said.endswith((",", ";", ":", "("))


def _holds_whole_answer(prompt: str, position: int) -> bool:
    return not (
        _holds_one_part(prompt, position) or _stands_in_material(prompt, position)
    )


def _first_whole_answer_match(
    pattern: re.Pattern[str], prompt: str
) -> re.Match[str] | None:
    """The first stated limit that holds the whole answer, not one part of it."""
    for match in pattern.finditer(prompt):
        if _holds_whole_answer(prompt, match.start()):
            return match
    return None


def _describes_each_item(prompt: str, position: int) -> bool:
    """Whether the sentence leading to a count asks for it of each item."""
    return _PER_ITEM_RE.search(_lead(prompt, position)) is not None


def _total_sentence_count(prompt: str) -> re.Match[str] | None:
    """The first "in N" / "exactly N sentences" that counts the whole answer."""
    for match in _SENTENCE_COUNT_RE.finditer(prompt):
        if not _describes_each_item(prompt, match.start()) and _holds_whole_answer(
            prompt, match.start()
        ):
            return match
    return None


def _sentence_limit(prompt: str | None) -> int | None:
    """The sentence count the prompt holds the answer to, if it states one.

    An "at most N" or "no more than N" ceiling is read first; otherwise the first
    "in N sentences" or "exactly N sentences".
    """
    if prompt is None:
        return None
    match = next(
        (
            ceiling
            for ceiling in _SENTENCE_LIMIT_RE.finditer(prompt)
            if not _describes_each_item(prompt, ceiling.start())
            and _holds_whole_answer(prompt, ceiling.start())
        ),
        None,
    ) or _total_sentence_count(prompt)
    if match is None:
        return None
    raw = match.group(1).lower()
    return int(raw) if raw.isdigit() else SENTENCE_LIMIT_WORDS[raw]


def _word_limit(prompt: str | None) -> int | None:
    """The first "at most N words" limit the prompt sets on the whole answer."""
    match = _first_whole_answer_match(_WORD_LIMIT_RE, prompt or "")
    if match is None:
        return None
    raw = match.group(1).lower()
    return int(raw) if raw.isdigit() else SENTENCE_LIMIT_WORDS[raw]


class HandlerStatedLimit:
    """Reads the length limit a request states for the whole answer."""

    def handle(self, request: ModelStatedLimitRequest) -> ModelStatedLimits:
        """The sentence and word limits of ``request.prompt``, where it states them."""
        return ModelStatedLimits(
            sentences=_sentence_limit(request.prompt),
            words=_word_limit(request.prompt),
        )
