# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A bare why question through the in-process port (OMN-19432).

The named identifier makes the class prepend computed facts to the stated
prompt. Those facts are not material the caller handed over.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers import task_context
from omnimarket.handlers.task_context import Passage
from tests.unit.nodes.node_delegate_skill_orchestrator.test_omn26044_five_prompts_through_the_port import (
    _attempt_reasons,
    _delegate,
    _handler,
    _ScriptedEffect,
)

pytestmark = pytest.mark.unit

_PROMPT = "Why did OMN-123 fail on run_id?"
_UNKNOWN = "### ANSWER\nThe cause is unknown. The input does not say why."
_ANSWER = (
    "### ANSWER\nA run fails on an identifier most often when the record it "
    "names was never written, so the first thing to read is the store that "
    "should hold it, and then the log of the writer."
)


async def test_unknown_only_reply_is_refused_and_no_cause_rule_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effect = _ScriptedEffect([(_UNKNOWN, 12)])

    result = await _delegate(
        _handler(tmp_path, monkeypatch, effect), _PROMPT, "research"
    )

    assert "State only a cause the input gives." not in effect.calls[0].prompt
    assert result.quality_gate_passed is False
    assert any("UNANSWERED" in reason for reason in _attempt_reasons(result)), (
        _attempt_reasons(result)
    )


async def test_unknown_reply_is_accepted_beside_an_attached_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attached = task_context.TaskContext(
        texts=(Passage("2026-01-01T00:00:00 ERROR worker exited with code 137"),)
    )
    monkeypatch.setattr(task_context, "given", lambda: attached)
    effect = _ScriptedEffect([(_UNKNOWN, 12)])

    result = await _delegate(
        _handler(tmp_path, monkeypatch, effect), _PROMPT, "research"
    )

    assert "State only a cause the input gives." in effect.calls[0].prompt
    assert not any("UNANSWERED" in reason for reason in _attempt_reasons(result)), (
        _attempt_reasons(result)
    )
