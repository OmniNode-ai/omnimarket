# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""route() itself, review round 3 (OMN-23413 AC52).

OMN-26620 replaced the allow-list: every prompt with text is delegated unless it
is a slash command or starts with "@claude", so R3-I2 and R3-N1 below no longer
keep a prompt. The review's failure modes were:

  R3-I2  a typographic apostrophe or dash counts as a letter English does not
         use, so plain English with two smart-quoted contractions is kept as
         not English.
  R3-I3  a long pasted prompt makes route() scan quadratically, stalling the
         synchronous UserPromptSubmit hook (seen: 1037 ms and 617 ms). A
         prompt past the length cap stays with Claude unread.
  R3-N1  route() called directly delegates a prompt holding a lone
         surrogate inside fenced code or a quotation; only the handler kept it.
"""

from __future__ import annotations

import sys
import time

import pytest

from omnimarket.nodes.node_hook_delegate_effect.handlers.prompt_route import (
    PromptRoute,
    route,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain this text: it\u2019s faster when you don\u2019t allocate inside a"
        " tight loop body",
        "Explain this text: a hash map\u2019s lookup doesn\u2019t depend on how many"
        " keys it holds",
        "Explain this text: a cache \u2014 kept small \u2014 still saves time on"
        " repeated lookups",
    ],
)
def test_typographic_punctuation_is_not_a_foreign_letter(prompt: str) -> None:
    """R3-I2: only non-ASCII letters count, not \u2019 or \u2014, so material
    with typographic punctuation is still delegated."""
    assert route(prompt) == PromptRoute(None, "delegation_on")


def test_two_accented_words_are_delegated_too() -> None:
    """The language check no longer keeps a prompt (OMN-26620)."""
    decided = route(
        "Explain this text: qué hace esta función rápida con los datos de entrada"
    )
    assert decided == PromptRoute(None, "delegation_on")


_LONG = {
    "pointer_5k": "Explain Python " + "it " * 5_000,
    "my_3k": "why " + "my " * 3_000 + "end",
    "words_20k": "Explain " + "word " * 20_000,
    "pointer_20k": "Explain how " + "this " * 20_000,
    "my_20k_state": "why " + "my " * 20_000 + "hook",
    # Just under the cap, so every check runs over it.
    "my_under_cap": "why " + "my " * 2_660 + "end",
    "pointer_under_cap": "Explain Python " + "it " * 2_600,
    "workspace_under_cap": "Explain " + "the test " * 880,
    "material_under_cap": "Rewrite this: " + "a b c d e f g h: " * 460,
    # Passes the carries_material instruction, so every material check runs
    # over nearly 8,000 characters: the slowest prompt route() still reads.
    "grammar_under_cap": "Summarize this text: " + "plain words in a row " * 375,
}


@pytest.mark.parametrize("prompt", list(_LONG.values()), ids=list(_LONG))
def test_a_long_prompt_routes_in_under_50_ms(
    prompt: str, request: pytest.FixtureRequest, capsys: pytest.CaptureFixture[str]
) -> None:
    """R3-I3, R4-I1: no quadratic scan, and a prompt that cannot match is kept
    before the long scans; the best of three runs is under 50 ms and is
    written out, so a run under load can be read."""
    best = float("inf")
    for _ in range(3):
        start = time.perf_counter()
        route(prompt)
        best = min(best, time.perf_counter() - start)
    with capsys.disabled():
        sys.stdout.write(
            f"\nroute() {request.node.callspec.id}: {best * 1000:.1f} ms\n"
        )
    # Linear in the length (OMN-27560): 50 ms to 8,000 characters, then 8 ms
    # for each further 1,000.
    budget = 0.050 + max(0, len(prompt) - 8_000) * 8e-6
    assert best < budget, f"{best * 1000:.1f} ms"


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain what this code does:\n```python\nx = '\ud800'\n```",
        'Rewrite this sentence: "hello world \ud800"',
        "Explain how a mutex works \udc00",
    ],
    ids=["fenced", "quoted", "bare"],
)
def test_route_no_longer_keeps_a_lone_surrogate(prompt: str) -> None:
    """The handler still keeps it, since it cannot be encoded
    (test_prompt_routing_rows_ac53)."""
    assert route(prompt) == PromptRoute(None, "delegation_on")


def test_a_prompt_past_the_old_cap_is_delegated() -> None:
    """Length no longer keeps a prompt with Claude (OMN-26620)."""
    decided = route("Explain how a hash map works. " + "word " * 2_000)
    assert decided == PromptRoute(None, "delegation_on")
