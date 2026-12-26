# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Which text of a prompt claim grounding reads as facts (OMN-21367).

A prompt carries facts and instructions. An instruction that says
"finished" or "complete" is not evidence that anything is. The rules are
mechanical and the declared openings and request words live in the node
contract.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_claim_grounding import (
    ModelClaimGroundingPolicy,
)


def split_units(source: str) -> list[tuple[str, bool]]:
    """The prompt as units in order, each with whether it is a fenced block.

    A fenced block runs from a line whose stripped text starts with three
    backticks through the next such line, both included, and is one unit
    (True), blank lines and all. An opening fence with no closing line is not
    a block. Outside a fence, a paragraph is the consecutive non-blank lines
    between two blank lines (or a fence), joined with newlines, one unit
    (False). Every blank line outside a fence is its own unit ("", False), so
    that joining all units with a newline gives the source lines back.
    """
    lines = source.split("\n")
    units: list[tuple[str, bool]] = []
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("```") and any(
            later.strip().startswith("```") for later in lines[i + 1 :]
        ):
            fence_start = i
            i += 1
            while not lines[i].strip().startswith("```"):
                i += 1
            i += 1
            units.append(("\n".join(lines[fence_start:i]), True))
        elif stripped == "":
            units.append(("", False))
            i += 1
        else:
            para_start = i
            i += 1
            while (
                i < len(lines)
                and lines[i].strip() != ""
                and not lines[i].strip().startswith("```")
            ):
                i += 1
            units.append(("\n".join(lines[para_start:i]), False))
    return units


def opens_instruction(paragraph: str, policy: ModelClaimGroundingPolicy) -> bool:
    """Whether the paragraph's first line matches a declared instruction opening.

    Each entry of ``policy.instruction_opening_patterns`` is a Python re
    pattern, tried with ``re.match`` against the first line only.
    """
    first_line = paragraph.split("\n", 1)[0]
    for pattern in policy.instruction_opening_patterns:
        if re.match(pattern, first_line):
            return True
    return False


def is_request(sentence: str, policy: ModelClaimGroundingPolicy) -> bool:
    """Whether one sentence is a request rather than a fact.

    True only when its first word, after an optional list marker
    (-, *, +, ``1.`` or ``1)``) and an optional "please" (with or without a
    comma), is a declared request word, that word is not followed by ``:``
    or ``=``, no pattern of ``policy.anchor_patterns`` matches anywhere in
    the sentence, and either the word is in ``policy.request_words`` or it
    is in ``policy.request_words_also_nouns`` and the next word, after
    whitespace only, is in ``policy.request_followers``. All words are
    compared without case. A word is letters, apostrophes and hyphens,
    starting with a letter. Every other sentence is a fact.
    """
    m = re.match(r"^\s*(?:[-*+]|\d+[.)])\s*", sentence)
    remainder = sentence[m.end() :] if m else sentence
    m2 = re.match(r"^please\s*,?\s+", remainder, re.IGNORECASE)
    if m2:
        remainder = remainder[m2.end() :]
    m3 = re.match(r"^([A-Za-z][A-Za-z'-]*)", remainder)
    if not m3:
        return False
    first_word = m3.group(1).lower()
    if first_word in {w.lower() for w in policy.request_words}:
        pass
    elif first_word in {w.lower() for w in policy.request_words_also_nouns}:
        rest = remainder[m3.end() :]
        if not rest or not rest[0].isspace():
            return False
        m_next = re.match(r"\s+([A-Za-z][A-Za-z'-]*)", rest)
        if not m_next or m_next.group(1).lower() not in {
            w.lower() for w in policy.request_followers
        }:
            return False
    else:
        return False
    after_pos = m3.end()
    if after_pos < len(remainder) and remainder[after_pos] in (":", "="):
        return False
    return all(not re.search(p, sentence) for p in policy.anchor_patterns)


def is_requirement(sentence: str, policy: ModelClaimGroundingPolicy) -> bool:
    """Whether one sentence is a requirement rather than a fact.

    True only when the sentence holds a requirement word, any entry of
    ``policy.requirement_words`` as a whole word or whole phrase without
    case, with the words of a phrase separated by whitespace; no pattern
    of ``policy.anchor_patterns`` matches anywhere in the sentence; and
    the subject of the sentence begins with a word of
    ``policy.reply_nouns``, after an optional list marker (``-``, ``*``,
    ``+``, ``1.`` or ``1)``) and one optional word of
    ``policy.reply_determiners``, without case. A word is letters,
    apostrophes and hyphens starting with a letter. Every other sentence
    is a fact.
    """
    for entry in policy.requirement_words:
        parts = entry.split()
        if not parts:
            continue
        pattern = (
            r"(?<![A-Za-z'-])"
            + r"\s+".join(re.escape(part) for part in parts)
            + r"(?![A-Za-z'-])"
        )
        if re.search(pattern, sentence, re.IGNORECASE):
            break
    else:
        return False
    if any(re.search(p, sentence) for p in policy.anchor_patterns):
        return False
    m = re.match(r"^\s*(?:[-*+]|\d+[.)])\s*", sentence)
    remainder = sentence[m.end() :] if m else sentence
    m_word = re.match(r"^([A-Za-z][A-Za-z'-]*)", remainder)
    if not m_word:
        return False
    if m_word.group(1).lower() in {w.lower() for w in policy.reply_determiners}:
        rest = remainder[m_word.end() :]
        m_next = re.match(r"\s+([A-Za-z][A-Za-z'-]*)", rest)
        if not m_next:
            return False
        subject_word = m_next.group(1).lower()
    else:
        subject_word = m_word.group(1).lower()
    return subject_word in {w.lower() for w in policy.reply_nouns}


def fact_text(source: str, policy: ModelClaimGroundingPolicy) -> str:
    """The text of the prompt that counts as facts.

    Takes ``split_units(source)`` in order. A fenced unit is kept whole. An
    unfenced paragraph for which ``opens_instruction`` is True is dropped
    whole. Otherwise each of its lines is cut into sentences after ``.``,
    ``!`` or ``?`` followed by whitespace; sentences for which ``is_request``
    or ``is_requirement`` is True are dropped and the rest are rejoined with
    one space. A line that loses every sentence is dropped, so it leaves no
    empty line. A blank-line unit is kept as an empty line. Kept lines and
    units are joined with newlines in their order. When nothing but
    whitespace is left, returns "".
    """
    units = split_units(source)
    result_parts: list[str] = []

    for text, is_fenced in units:
        if is_fenced:
            # Fenced unit is kept whole
            result_parts.append(text)
        elif text == "":
            # Blank-line unit is kept as an empty line
            result_parts.append("")
        elif opens_instruction(text, policy):
            # Unfenced paragraph that opens an instruction is dropped whole
            continue
        else:
            # Process each line: cut into sentences, drop requests
            kept_lines: list[str] = []
            for line in text.split("\n"):
                # Split into sentences after ., ! or ? followed by whitespace
                sentences = re.split(r"(?<=[.!?])\s+", line)
                kept_sentences = [
                    s
                    for s in sentences
                    if not (is_request(s, policy) or is_requirement(s, policy))
                ]
                if kept_sentences:
                    kept_lines.append(" ".join(kept_sentences))
            # A line that loses every sentence is dropped
            if kept_lines:
                result_parts.append("\n".join(kept_lines))

    result = "\n".join(result_parts)
    return result if result.strip() else ""


__all__: list[str] = [
    "fact_text",
    "is_request",
    "is_requirement",
    "opens_instruction",
    "split_units",
]
