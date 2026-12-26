# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A prompt's sentence ceiling and the sentence count held to it."""

from __future__ import annotations

import re

SENTENCE_LIMIT_WORDS: dict[str, int] = {
    word: value
    for value, word in enumerate(
        (
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ),
        start=1,
    )
}
_SENTENCE_LIMIT_RE = re.compile(
    r"\b(?:at\s+most|no\s+more\s+than)\s+(\d+|" + "|".join(SENTENCE_LIMIT_WORDS) + r")"
    r"\s+sentences?\b",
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


def first_whole_answer_match(
    pattern: re.Pattern[str], prompt: str
) -> re.Match[str] | None:
    """The first stated limit that holds the whole answer, not one part of it."""
    for match in pattern.finditer(prompt):
        if not _holds_one_part(prompt, match.start()):
            return match
    return None


def _total_sentence_count(prompt: str) -> re.Match[str] | None:
    """The first "in N" / "exactly N sentences" that counts the whole answer."""
    for match in _SENTENCE_COUNT_RE.finditer(prompt):
        lead = _SENTENCE_END_RE.split(prompt[: match.start()])[-1]
        if _PER_ITEM_RE.search(lead) is None and not _holds_one_part(
            prompt, match.start()
        ):
            return match
    return None


def sentence_limit(prompt: str | None) -> int | None:
    """The sentence count the prompt holds the answer to, if it states one.

    An "at most N" or "no more than N" ceiling is read first; otherwise the first
    "in N sentences" or "exactly N sentences".
    """
    if prompt is None:
        return None
    match = first_whole_answer_match(
        _SENTENCE_LIMIT_RE, prompt
    ) or _total_sentence_count(prompt)
    if match is None:
        return None
    raw = match.group(1).lower()
    return int(raw) if raw.isdigit() else SENTENCE_LIMIT_WORDS[raw]


_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
# A sentence ends at . ! or ? (plus closing quotes or brackets), then whitespace,
# then the start of another sentence. A dot inside a version, a file name or a
# number is not followed by whitespace, and "e.g. foo" continues in lower case.
_SENTENCE_BOUNDARY_RE = re.compile(
    r"""(?<=[.!?])["')\]*_]*\s+(?=["'(\[`*_]*[A-Z0-9])"""
)
_SENTENCE_ABBREVIATION_RE = re.compile(r"(?:\be\.g|\bi\.e|\bvs|\bcf|\betc)\.$", re.I)


def count_prose_sentences(content: str) -> int:
    """Count sentences the way the limit is read: a list item is one sentence.

    A semicolon run-on is one sentence, a soft-wrapped line continues its
    paragraph, and code spans never end one. This is a count for a ceiling, not
    a parser: the 120-answer calibration set agrees with a careful reading on
    every answer's side of its limit.
    """
    text = _CODE_SPAN_RE.sub("X", content)
    items: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        current: str | None = None
        for line in block.splitlines():
            if not line.strip():
                continue
            if _LIST_ITEM_RE.match(line) or line.lstrip().startswith("#"):
                if current is not None:
                    items.append(current)
                current = _LIST_ITEM_RE.sub("", line).strip().lstrip("#").strip()
            else:
                current = (
                    line.strip() if current is None else f"{current} {line.strip()}"
                )
        if current is not None:
            items.append(current)
    count = 0
    for item in items:
        if not item:
            continue
        count += 1 + sum(
            1
            for match in _SENTENCE_BOUNDARY_RE.finditer(item)
            if not _SENTENCE_ABBREVIATION_RE.search(item[: match.start()])
        )
    return count
