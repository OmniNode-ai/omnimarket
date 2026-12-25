# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A program counts the words of delimited texts for the judge (OMN-28295).

The judge cannot count reliably: it accepted a recorded answer that passed a
64-word text against a 40 to 60 word rule. Summarization keeps the answer gate
contract's prompt, which measured better on its recorded set.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.judge_measured_counts import with_measured_counts
from omnimarket.models.delegation.wire.model_answer_gate_request import (
    ModelAnswerJudgeCall,
    ModelIndependentJudgeVerdict,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch,
)
from omnimarket.nodes.node_delegation_answer_gate_compute.handlers.judge_selection import (
    answer_gate_contract,
    render_judge_prompt,
)

pytestmark = pytest.mark.unit

_LONG = " ".join(["word"] * 64)
_SOURCE = (
    "### audio\nPROMPT:\nOne paragraph of 40 to 60 words.\n"
    f"ANSWER C:\n<<<\n{_LONG}\n>>>\n"
    "ANSWER D:\n<<<\n- **Added:** two words\n>>>\n"
    "### seed\nANSWER A:\n<<<\n>>>\n"
)


def _render(source: str, task_type: str = "reasoning") -> tuple[str, str]:
    return with_measured_counts(
        render_judge_prompt(
            instruction="", source=source, answer="the reply", task_type=task_type
        ),
        source=source,
        task_type=task_type,
    )


def test_delimited_texts_are_counted_after_the_answer() -> None:
    system, user = _render(_SOURCE)
    measured = user[user.index("ANSWER:\nthe reply") :]
    assert "- audio / ANSWER C: 64 words" in measured
    assert "- audio / ANSWER D: 3 words" in measured
    assert "- seed / ANSWER A: 0 words" in measured
    assert "MEASURED" in system


def test_a_request_without_delimited_texts_keeps_its_prompt() -> None:
    system, user = _render("the request")
    assert "MEASURED" not in system + user
    assert user == "SOURCE:\nthe request\n\nANSWER:\nthe reply"


def test_summarization_keeps_the_contract_prompt() -> None:
    system, user = _render(_SOURCE, task_type="summarization")
    assert system == str(answer_gate_contract()["judge_prompt"]["system"])
    assert "MEASURED" not in user


@pytest.mark.asyncio
async def test_the_dispatch_port_sends_the_counts_to_the_judge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[ModelAnswerJudgeCall] = []

    async def judge(call: ModelAnswerJudgeCall) -> ModelIndependentJudgeVerdict:
        calls.append(call)
        raise RuntimeError("the call is all this test reads")

    monkeypatch.setattr(
        dispatch,
        "select_independent_judge",
        lambda *_: {"backend_id": "judge", "model_name": "gemini-judge"},
    )
    monkeypatch.setattr(dispatch, "load_bifrost_backends", list)
    await dispatch.LocalDelegationDispatchPort._independent_judge_verdict(
        None,  # type: ignore[arg-type]
        producer_model_id="glm-producer",
        source=_SOURCE,
        answer="the reply",
        task_type="reasoning",
        answer_judge=judge,
    )
    assert "- audio / ANSWER C: 64 words" in calls[0].user_prompt
