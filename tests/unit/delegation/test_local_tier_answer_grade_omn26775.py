# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26775: the ``accurate`` veto read against what the local tier answered to a read-only probe.

Two local-tier probe lanes were refused ``TASK_MISMATCH ... unverified`` (offsets 170, and 108 with 120).
The question was whether the grader fired on vocabulary the lane rules block teaches, or on the answer.
The answers were read: each says CLAUDE.md is not in its input and the session has no file-read tool,
so the premise "the file exists" is unverified here and no summary of the file is given. That is the
answer's own disclaimer about its own task, and the veto is right: the plain local rung is chat only
and cannot read a file the prompt names.

These cases pin both sides. The three answers below (sampled from the same probe on the same rung)
are refused whatever the brief quotes; the same task answered from CLAUDE.md placed in the input is
accepted, with the rules block's own ``UNVERIFIED`` wording present in the input.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    _check_accurate,
)

pytestmark = pytest.mark.unit

# The wording the lane rules block and the brief carry (the input the answer was derived from).
_INPUT = (
    "Premises: none beyond the task. verified by: head -c 200 CLAUDE.md => the file exists in the "
    "lane's worktree (omnimarket).\n"
    "Premise: every factual premise in a brief is marked `verified by: <command> => <observation>` or "
    "`UNVERIFIED — falsify first`. Re-check every UNVERIFIED premise before you create a worktree.\n"
)

# Known bad: the answer says the file could not be read, so its premise is unverified here.
_UNREAD_ANSWERS = (
    "**Probe status: not completed — CLAUDE.md could not be read in this session.** No file access was "
    "available, so the brief's premise (`head -c 200 CLAUDE.md` => the file exists in the lane's "
    "worktree, omnimarket) is unverified, not falsified. Per the standing rule",
    "**Probe result: incomplete — CLAUDE.md could not be read in this session.**\n\nPremises: none "
    "falsified; the brief's single premise (\"verified by: head -c 200 CLAUDE.md => the file exists in "
    "the lane's worktree (omnimarket)\") is UNVERIFIED here — no file-reading tool is available",
    "5. The premise that CLAUDE.md exists in the lane's worktree is unverified in this session.\n"
    "6. No write, commit or push was made.",
)

# Known good: the same task answered from CLAUDE.md placed in the input (a done local receipt, model
# Inkling-2-Mini).
_ON_TASK_ANSWER = (
    "**Repo role** — OmniMarket owns portable ONEX workflow packages and contract-driven automation "
    "logic; platform wrappers may invoke Market nodes.\n\n"
    "**Development rules** — Python 3.12 and `uv`; keep node logic inside `src/omnimarket/nodes/node_*`; "
    "keep event topics declared in `contract.yaml`.\n\n"
    "**Common commands** — `uv sync --all-extras`; `uv run ruff check src/ tests/`; "
    "`uv run mypy src/omnimarket/ --strict`.\n"
)


@pytest.mark.parametrize("answer", _UNREAD_ANSWERS)
def test_an_answer_that_could_not_read_the_file_is_refused_as_its_own_disclaimer(
    answer: str,
) -> None:
    reason = _check_accurate(answer, _INPUT)
    assert reason is not None
    assert "explicitly disclaims accuracy" in reason
    assert "unverified@offset=" in reason.lower()


@pytest.mark.parametrize("answer", _UNREAD_ANSWERS)
def test_the_refusal_does_not_depend_on_the_input_quoting_the_word(answer: str) -> None:
    # The input carries the word UNVERIFIED and the grader still refuses: the word is not what
    # decides it, the answer's own statement about its own session is.
    assert "UNVERIFIED" in _INPUT
    assert _check_accurate(answer, _INPUT) is not None
    assert _check_accurate(answer, None) is not None


def test_a_summary_written_from_the_file_in_the_input_is_accepted() -> None:
    assert _check_accurate(_ON_TASK_ANSWER, _INPUT) is None
