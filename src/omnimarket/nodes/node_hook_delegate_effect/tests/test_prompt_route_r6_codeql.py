# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CodeQL on omnimarket#7354 (2026-12-04) flagged two patterns in prompt_route.py
that let a prompt through. Failure modes: C1 a block or HTML comment in pasted
code is read only up to the end of its first line, so a back-reference or a
command on a later line of the comment is not read and the prompt is delegated;
C2 the back-reference pattern's "before" at the end of a text fails when
punctuation follows it, so a comment ending "as it was before." is delegated."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_hook_delegate_effect.handlers.prompt_route import route

pytestmark = pytest.mark.unit

FENCE = "`" * 3


def _code(lang: str, body: str) -> str:
    return "Explain this code:\n" + FENCE + lang + "\n" + body + "\n" + FENCE


_MUST_STAY = [
    _code("html", "<!-- note:\nfix it the same way as before -->\n<p>Hi</p>"),
    _code("html", "<!--\nrun git push origin main after this\n-->\n<p>Hi</p>"),
    _code("css", "/* note:\nfix it the same way as before */\np { color: red; }"),
    _code("python", "# as it was before.\nx = 1"),
    _code("python", "# x = 1 before?\nx = 1"),
]


@pytest.mark.parametrize("prompt", _MUST_STAY)
def test_a_later_comment_line_or_a_closing_before_is_delegated(
    prompt: str,
) -> None:
    """The comment scans no longer keep a prompt (OMN-26620)."""
    assert route(prompt) == (None, "delegation_on")


_STILL_DELEGATED = [
    _code("html", "<!-- greeting -->\n<p>Hi</p>"),
    _code("python", "# add one\nx = 1 + 1"),
]


@pytest.mark.parametrize("prompt", _STILL_DELEGATED)
def test_a_plain_comment_is_still_delegated(prompt: str) -> None:
    """Positive control: a comment with nothing to read still delegates."""
    result = route(prompt)
    assert result.outcome is None, result.rule
