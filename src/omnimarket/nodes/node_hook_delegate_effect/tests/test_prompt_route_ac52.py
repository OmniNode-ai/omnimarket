# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook decides before it delegates (OMN-23413 AC52, Amendment 18).

Only a self-contained prompt goes to the delegation model: one that asks to
write, explain or draft from text already in the prompt. A prompt that names a
file, path, command, account, service or the user's machine, needs a tool, or
refers back to the conversation stays with Claude, and no model is called.

Failure modes, each caught below:

  R1  a deny-list misses a prompt that needs the machine or the conversation
      and the model answers it from nothing (run d30d2622: "eod the start the
      day 12 hours" was delegated; the answer said the input held nothing).
  R2  the decision is left to the model: a must-stay prompt reaches the
      delegate and relies on it declining. The stub below fails the test the
      moment it is called for a must-stay prompt.
  R3  a reference word ("this", "it", "above") sends a prompt to Claude even
      when the text it points at is in the prompt itself, so self-contained
      drafting stops being delegated.
  R4  the allow-list is so narrow that ordinary explain / write / draft
      prompts stop being delegated (bar: at least 90% of them still are).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    EnumPromptDelegateOutcome,
    ModelDelegateCliRun,
    ModelPromptDelegateRequest,
)

pytestmark = pytest.mark.unit

_ANSWER = "A short, correct answer."

# --- the table -----------------------------------------------------------------
# Each must-stay prompt carries what ties it to the session.

MUST_STAY: list[tuple[str, str]] = [
    # R1: the recorded misroute and the two named in Amendment 18.
    ("eod the start the day 12 hours", "machine: the user's own workflow command"),
    ("which hooks onex toggle installed?", "command and machine"),
    ("fix the broken dashboard", "service, needs a tool"),
    # A file or a path.
    ("what does src/omnimarket/cli.py do?", "path"),
    ("explain the error in ~/.claude/settings.json", "path"),
    ("summarize the README.md for me", "file"),
    # A command.
    ("explain what git status shows right now", "command, live state"),
    ("explain the output of docker ps", "command"),
    # An account or a service.
    ("why did my last CI run fail?", "account and service"),
    ("explain the latest comment on OMN-23413", "service: the ticket"),
    ("what's in my Slack inbox?", "service and account"),
    ("what is my GitHub username?", "account"),
    ("write a summary of the discussion on PR #7169", "service: the PR"),
    # The user's machine.
    ("how much disk space is left on this computer?", "machine"),
    ("is the staging server up?", "machine: a host"),
    # Needs a tool.
    ("draft the commit message for the staged changes", "tool: reads the repo"),
    # Refers back to the conversation.
    ("explain why it failed", "it"),
    ("do it", "do it"),
    ("same as before but for the other repo", "same as before"),
    ("rewrite the paragraph above in plain English", "above"),
    ("explain that error again", "that"),
    ("draft a reply to this", "this"),
    (
        "Explain how a mutex differs from a semaphore, like we discussed earlier",
        "earlier conversation",
    ),
]

SELF_CONTAINED: list[str] = [
    "Explain how a mutex differs from a semaphore",
    "Write one short sentence explaining what a hash map is.",
    "What happens when a hash map resizes?",
    "Explain what a binary search is",
    "How do TCP and UDP differ?",
    "Write a Python function that reverses a singly linked list.",
    "Draft a two-sentence apology for missing a meeting.",
    "Explain the difference between a process and a thread in plain language.",
    "Write a haiku about autumn rain.",
    "What is the worst-case time complexity of quicksort?",
    # R3: the reference word points at text inside the prompt.
    'Rewrite this sentence to sound more formal: "we gonna ship the thing tmrw, ok?"',
    "Explain what this regex matches: ^[a-z0-9_]{3,16}$",
    (
        "Write a SQL query that counts orders per customer from a table "
        "orders(id, customer_id, total)."
    ),
    "Draft a short welcome email for a new teammate joining the data team.",
    (
        "Explain what this Python code does:\n"
        "```python\n"
        "def f(xs):\n"
        "    return [x * 2 for x in xs if x % 2]\n"
        "```"
    ),
    "What is the difference between a list and a tuple in Python?",
    'Translate "good morning, how are you?" into Spanish.',
    (
        "Summarize this in one sentence: Caching stores the result of an "
        "expensive call so that later calls with the same input return quickly, "
        "at the cost of memory and the risk of serving stale data."
    ),
]


# --- the stubs -----------------------------------------------------------------


class _MustNotBeCalled:
    """R2: a delegate that fails the test if the hook calls it at all."""

    def __init__(self, prompt: str) -> None:
        self.prompt = prompt
        self.calls = 0

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls += 1
        pytest.fail(f"the hook called the delegation model for {self.prompt!r}")


class _Answers:
    """A delegate that answers every call and counts them."""

    def __init__(self) -> None:
        self.calls = 0

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls += 1
        doc = {
            "run_id": f"r-{self.calls}",
            "result": {"response": _ANSWER, "model_name": "Qwen3.8-27B"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(doc)
        )


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _request(prompt: str) -> ModelPromptDelegateRequest:
    return ModelPromptDelegateRequest(prompt=prompt, session_id="ac52")


# --- the tests -----------------------------------------------------------------


def test_the_table_meets_the_amendment_18_sizes() -> None:
    assert len(MUST_STAY) >= 15
    assert len(SELF_CONTAINED) >= 15
    named = {prompt for prompt, _ in MUST_STAY}
    for required in (
        "eod the start the day 12 hours",
        "which hooks onex toggle installed?",
        "fix the broken dashboard",
    ):
        assert required in named


@pytest.mark.parametrize(("prompt", "why"), MUST_STAY, ids=[p for p, _ in MUST_STAY])
def test_a_must_stay_prompt_goes_to_claude_without_a_model_call(
    prompt: str, why: str
) -> None:
    """R1, R2."""
    stub = _MustNotBeCalled(prompt)
    result = build_prompt_handler(stub).handle(_request(prompt))
    assert stub.calls == 0, f"delegated ({why})"
    assert result.outcome is not EnumPromptDelegateOutcome.ANSWERED
    assert result.hook_output == ""


def test_at_least_ninety_percent_of_self_contained_prompts_are_delegated() -> None:
    """R3, R4."""
    missed = []
    for prompt in SELF_CONTAINED:
        stub = _Answers()
        result = build_prompt_handler(stub).handle(_request(prompt))
        if stub.calls != 1 or result.outcome is not EnumPromptDelegateOutcome.ANSWERED:
            missed.append((prompt, str(result.outcome)))
    need = math.ceil(0.9 * len(SELF_CONTAINED))
    delegated = len(SELF_CONTAINED) - len(missed)
    assert delegated >= need, (
        f"{delegated}/{len(SELF_CONTAINED)} delegated, need {need}; kept: {missed}"
    )
