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


# OMN-18925: a stated limit holds. It is dropped only where the count is plainly
# inside material the prompt hands over, or counts one item of it. In run
# ebdfc410 the words "ground in one sentence", standing in the facts, set a one
# sentence limit.
# A quote opens after a non-word character, so an inch mark (5") opens nothing.
_QUOTED_RE = re.compile(
    r'```.*?```|`[^`\n]*`|(?<!\w)"(?=\S)[^"\n]*(?<=\S)"(?!\w)|“[^”\n]*”',
    re.DOTALL,
)
_MATERIAL_NAMES = (
    r"(?:facts?(?:[ \t]+table)?|material|context|input|data|notes?|logs?"
    r"|transcript|source|document)\b"
)
_MATERIAL_HEADER_RE = re.compile(
    rf"(?:^|(?<=[.!?] ))[ \t]*(?:#{{1,6}}[ \t]*{_MATERIAL_NAMES}"
    rf"|(?:\*\*)?(?:the[ \t]+)?{_MATERIAL_NAMES}[^\n:.!?]{{0,40}}:)",
    re.IGNORECASE | re.MULTILINE,
)
_LINE_MARK_RE = re.compile(r"^\s*(?:[-*+•]\s+|[|>]\s*|\d+[.)]\s+)")
_ASK_VERBS = (
    r"(?:write|summari[sz]e|answer|reply|respond|explain|describe|give|provide"
    r"|keep|use|limit|return|state|list|classify|rewrite|draft|produce|compose"
    r"|tell|define|report|say|make|condense|stay|hold|be|do not|don't|turn|put"
    r"|cut|shorten|name)\b"
)
# A sentence that asks or requires something of the answer is never material.
_ASK_RE = re.compile(
    rf"(?:^|[,;:]|\b(?:and|then|please|also|now|next)\b,?)\s*{_ASK_VERBS}"
    r"|\byour (?:answer|reply|response|summary|output)\b"
    r"|\b(?:must|should|please)\b|\b(?:needs?|has|have) to\b"
    r"|^(?:what|why|how|which|who|where|when)\b"
    r"|\b(?:i|we) (?:need|want|would like)\b"
    r"|\b(?:can|could|would|will) you\b"
    r"|\b(?:length|limit|format)\s*:"
    r"|\?$",
    re.IGNORECASE,
)
# A sentence reports a count when it opens on its subject and a past tense verb
# leads to the count with no clause break between, or one follows the count
# ("2 sentences were graded").
_SUBJECT_RE = re.compile(
    r"^(?:[^:\n]{0,40}:\s*)?(?:the|it|its|they|their|he|she|this|that|these|those)\b",
    re.IGNORECASE,
)
_REPORTS_RE = re.compile(
    r"\b(?:was|were|had|gave|put|said|wrote|asked|told|found|held|got|made|took"
    r"|ran|came|stated|reported|refused|graded|counted|sent|returned|answered"
    r"|turned|summarized)\b[^,;:]*$",
    re.IGNORECASE,
)
_REPORTED_RE = re.compile(r"\s*(?:was|were)\b", re.IGNORECASE)
_NAMES_ANSWER_RE = re.compile(
    r"\b(?:answer|reply|response|summary|output|paragraph)\b", re.IGNORECASE
)
# A count of one item: the sentence is opened "for each", or the words of its
# last asking clause count "each" one up to the count. "for each reader" later in
# a sentence names an audience. A bare "in N sentences" counts "every" one too;
# a ceiling there may well be for all of them, so it is held.
_FOR_EACH_RE = re.compile(
    r"^\W*(?:please\s+)?(?:for\s+)?(?:each|every)\b|,\s*for\s+each\b", re.IGNORECASE
)
_NEW_ASK_RE = re.compile(
    rf"(?:\band\b|\bthen\b|[,;])(?=\s*(?:then\s+)?{_ASK_VERBS})", re.IGNORECASE
)
_EACH_RE = re.compile(r"(?<!\bfor )\beach\b(?!\s+other\b)[^,;:]*$", re.IGNORECASE)
_EVERY_RE = re.compile(
    r"(?<!\bfor )\bevery\b(?![^,;:]*\b(?:below|above)\b)[^,;:]*$", re.IGNORECASE
)


# The sentence around a count is read this far each way, so a prompt that holds
# thousands of counts is read in linear time.
_LEAD_CHARS = 2000


def _lead(prompt: str, position: int) -> str:
    """The text of the sentence that leads to ``position``."""
    line_start = prompt.rfind("\n", 0, position) + 1
    window = prompt[max(line_start, position - _LEAD_CHARS) : position]
    return _SENTENCE_END_RE.split(window)[-1]


def _rest(prompt: str, position: int) -> str:
    """The text of the sentence from ``position`` to the mark that ends it."""
    window = prompt[position : position + _LEAD_CHARS]
    end = _SENTENCE_END_RE.search(window)
    return window[: end.end()].rstrip() if end else window


@lru_cache(maxsize=8)
def _material_marks(
    prompt: str,
) -> tuple[tuple[tuple[int, int], ...], int | None, frozenset[int]]:
    """The quoted spans, the first material header's end, and the material lines.

    A material line starts in the list block a material header opens: the list
    items, indented lines and blank lines directly under it.
    """
    quoted = tuple(match.span() for match in _QUOTED_RE.finditer(prompt))
    first = _MATERIAL_HEADER_RE.search(prompt)
    block: set[int] = set()
    inside = False
    start = 0
    for line in prompt.split("\n"):
        header = _MATERIAL_HEADER_RE.search(line)
        if header:
            # A header followed by prose on its own line opens no list.
            inside = not any(mark in line[header.end() :] for mark in ".!?")
        elif line.strip() and not (line[0].isspace() or _LINE_MARK_RE.match(line)):
            inside = False
        elif inside:
            block.add(start)
        start += len(line) + 1
    return quoted, first.end() if first else None, frozenset(block)


def _stands_in_material(prompt: str, match: re.Match[str]) -> bool:
    """Whether the count of ``match`` stands in material, not in an ask."""
    position = match.start()
    quoted, header_end, block = _material_marks(prompt)
    index = bisect_right(quoted, (position, len(prompt))) - 1
    if index >= 0 and position < quoted[index][1]:
        return True
    line_start = prompt.rfind("\n", 0, position) + 1
    listed = _LINE_MARK_RE.match(prompt[line_start:position]) is not None
    lead = _lead(prompt, position)
    sentence = _LINE_MARK_RE.sub("", lead + _rest(prompt, position))
    if _ASK_RE.search(sentence) is not None:
        return False
    # A line that is the count and nothing else is a requirement, not a fact.
    if sentence.strip(" .!*").lower() == match.group(0).lower():
        return False
    if header_end is not None and header_end <= position:
        if listed and line_start in block:
            return True
        return _REPORTED_RE.match(prompt, match.end()) is not None or (
            _SUBJECT_RE.match(sentence) is not None
            and _REPORTS_RE.search(lead) is not None
        )
    # With no header, only a list item that words a bare count onto a thing
    # ("- the ground in one sentence") describes that item.
    item = _LINE_MARK_RE.sub("", lead)
    return (
        listed
        and match.re is _SENTENCE_COUNT_RE
        and item.lower().startswith("the ")
        and _NAMES_ANSWER_RE.search(item) is None
    )


def _holds_whole_answer(prompt: str, match: re.Match[str]) -> bool:
    return not (
        _holds_one_part(prompt, match.start()) or _stands_in_material(prompt, match)
    )


def _first_whole_answer_match(
    pattern: re.Pattern[str], prompt: str
) -> re.Match[str] | None:
    """The first stated limit that holds the whole answer, not one part of it."""
    for match in pattern.finditer(prompt):
        if _holds_whole_answer(prompt, match):
            return match
    return None


def _describes_each_item(prompt: str, match: re.Match[str]) -> bool:
    """Whether the sentence leading to ``match`` asks for it of each item."""
    lead = _lead(prompt, match.start())
    if _FOR_EACH_RE.search(lead) is not None:
        return True
    clause = _NEW_ASK_RE.split(lead)[-1]
    if _EACH_RE.search(clause) is not None:
        return True
    return match.re is _SENTENCE_COUNT_RE and _EVERY_RE.search(clause) is not None


def _whole_answer_sentences(
    pattern: re.Pattern[str], prompt: str
) -> re.Match[str] | None:
    """The first sentence count that is for the whole answer, not for each item."""
    for match in pattern.finditer(prompt):
        if not _describes_each_item(prompt, match) and _holds_whole_answer(
            prompt, match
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
    match = _whole_answer_sentences(
        _SENTENCE_LIMIT_RE, prompt
    ) or _whole_answer_sentences(_SENTENCE_COUNT_RE, prompt)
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
