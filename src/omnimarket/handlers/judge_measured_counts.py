# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Word counts of a request's delimited texts, for the independent judge (OMN-28295).

The judge cannot count words reliably: it accepted a recorded answer that passed
a 64-word text against a 40 to 60 word rule. A program counts them and the judge
applies the request's rule. A task class takes part by declaring
``measured_counts`` on its prompt in the independent-judge configuration.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from importlib.resources import files

import yaml

# A markdown heading, or a text delimited by "<<<" and ">>>" lines with the line
# before it as its label. One pattern, so a heading inside a delimited text is
# part of that text and never names the next one.
_HEADING_OR_DELIMITED = re.compile(
    r"^#+[ \t]*([^\n]*)$|^(?:([^\n]*)\n)?<<<\n(.*?)^>>>$", re.MULTILINE | re.DOTALL
)


@lru_cache(maxsize=1)
def _measured_prompts() -> Mapping[str, Mapping[str, str]]:
    """Each task class's declared ``measured_counts`` rule and header."""
    text = (
        files("omnimarket")
        .joinpath("configs", "delegation_independent_judge.v1.yaml")
        .read_text(encoding="utf-8")
    )
    by_class = yaml.safe_load(text)["judge_prompt_by_task_class"]
    return {
        str(name): prompt["measured_counts"]
        for name, prompt in by_class.items()
        if "measured_counts" in prompt
    }


def measured_word_counts(source: str) -> list[str]:
    """One ``- heading / label: n words`` line per delimited text in ``source``.

    A word is a whitespace-separated token holding a letter or a digit, so a
    bullet or markup mark standing alone is not counted.
    """
    heading = ""
    lines: list[str] = []
    for match in _HEADING_OR_DELIMITED.finditer(source):
        if match.group(3) is None:
            heading = match.group(1).strip()
            continue
        label = (match.group(2) or "").strip().rstrip(":")
        name = " / ".join(part for part in (heading, label) if part)
        words = sum(1 for token in match.group(3).split() if re.search(r"\w", token))
        lines.append(f"- {name}: {words} words")
    return lines


def with_measured_counts(
    prompt: tuple[str, str], *, source: str, task_type: str
) -> tuple[str, str]:
    """``prompt`` (system, user) with the counts of ``source``'s delimited texts.

    Unchanged when the class declares no ``measured_counts`` or the source holds
    no delimited text.
    """
    declared = _measured_prompts().get(task_type)
    counts = measured_word_counts(source) if declared else []
    if declared is None or not counts:
        return prompt
    system, user = prompt
    return (
        f"{system}\n\n{declared['system']}",
        "\n".join([f"{user}\n\n{declared['header']}", *counts]),
    )


__all__ = ["measured_word_counts", "with_measured_counts"]
