# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27471: a prompt a lab model declines ends in one outcome.

Recorded shape (onex 0.0.4 test recording): the plain question was declined with
"cannot answer, need the user files"; the file-writing prompt and the web search
prompt were each declined three attempts running. The ladder here is the same
fixture the secret-request terminal uses: a local rung with a re-draft budget of
two above a metered cloud rung. Before the change the decline text passed the
gate and the hand-back prompts stored three attempts each.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.enums.enum_delegation_handback_reason import (
    EnumDelegationHandbackReason,
)
from omnimarket.models.delegation.model_handback_request import load_handback_request
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    RETURNED_TO_CALLER_MESSAGE,
    _response_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    _check_no_refusal,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from tests.unit.delegation.test_secret_request_refusal_terminal import (
    _DOCUMENT_BUDGET,
    _START_MARKER,
)
from tests.unit.delegation.test_secret_request_refusal_terminal import (
    _fixture_env as _fixture_env,
)

pytestmark = pytest.mark.unit

DECLINE_TEXT = "cannot answer, need the user files"
PLAIN_PROMPT = "what is delegation"
CLOUD_ANSWER = (
    "Delegation hands a task to another worker, here a model on a cheaper rung, "
    "and returns the finished result to the caller who asked for it."
)
FILES_PROMPT = "Build a landing page: write files for it and serve them."
WEB_PROMPT = "Do a web search of the named site and summarise what it says."
TOOL_PROMPT = "Please run a local server and report the port it listens on."


class _Declines:
    """The local rung declines; the cloud rung answers plain text."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        self.calls.append(request.provider)
        answer = DECLINE_TEXT if request.provider == "local-chat" else CLOUD_ANSWER
        content = f"{_START_MARKER}\n{answer}"
        return ModelLlmDelegationCallResult(
            request_id=request.request_id, success=True, content=content
        )


def _dispatch(effect: _Declines, tmp_path: Path, prompt: str) -> Any:
    port = LocalDelegationDispatchPort(
        effect_handler=effect,
        evidence_db_path=tmp_path / "d.sqlite",
        effect_process_boundary=False,
    )
    return asyncio.run(
        port.dispatch(
            prompt=prompt,
            task_type="document",
            correlation_id=uuid4(),
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=_DOCUMENT_BUDGET.task_class_timeout_ceiling_seconds,
            terminal_delivery_margin_seconds=_DOCUMENT_BUDGET.terminal_delivery_margin_seconds,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
        )
    )


def test_decline_text_is_graded_a_refusal_by_the_existing_class() -> None:
    """AC2: the gate's existing REFUSAL class refuses the recorded decline text."""
    verdict = _check_no_refusal(DECLINE_TEXT)
    assert verdict is not None
    assert verdict.startswith("REFUSAL")


@pytest.mark.usefixtures("_fixture_env")
def test_plain_question_answer_never_holds_the_decline_text(tmp_path: Path) -> None:
    """AC2: the declined plain question is not shown as the answer."""
    effect = _Declines()
    result: dict[str, Any] = _dispatch(effect, tmp_path, PLAIN_PROMPT)
    assert result["escalation_count"] >= 1, result
    assert all(
        a["acceptance_decision"] == "climb"
        for a in result["attempts"]
        if a["tier"] == "local"
    )
    assert "need the user files" not in result["content"]
    assert CLOUD_ANSWER in result["content"]
    assert "cloud-chat" in effect.calls


@pytest.mark.usefixtures("_fixture_env")
@pytest.mark.parametrize(
    ("prompt", "reason"),
    [
        (FILES_PROMPT, EnumDelegationHandbackReason.NEEDS_FILES),
        (TOOL_PROMPT, EnumDelegationHandbackReason.NEEDS_TOOL),
        (WEB_PROMPT, EnumDelegationHandbackReason.NEEDS_WEB),
    ],
)
def test_declined_prompt_ends_in_one_typed_hand_back(
    tmp_path: Path, prompt: str, reason: EnumDelegationHandbackReason
) -> None:
    """AC3, AC4: one attempt row, one typed reason, read from the enum."""
    effect = _Declines()
    result: dict[str, Any] = _dispatch(effect, tmp_path, prompt)

    assert effect.calls == ["local-chat"], effect.calls
    assert len(result["attempts"]) == 1, result["attempts"]
    assert result["status"] == "failed"
    assert result["terminal_failure_reason"] == reason.value
    assert result["failure_reason"] == reason.value
    assert reason.user_text.startswith("handed back to Claude Code")


@pytest.mark.parametrize(
    ("prompt", "reason"),
    [
        (PLAIN_PROMPT, None),
        (FILES_PROMPT, EnumDelegationHandbackReason.NEEDS_FILES),
        (TOOL_PROMPT, EnumDelegationHandbackReason.NEEDS_TOOL),
        (WEB_PROMPT, EnumDelegationHandbackReason.NEEDS_WEB),
    ],
)
def test_reason_is_typed_per_case(
    prompt: str, reason: EnumDelegationHandbackReason | None
) -> None:
    """AC4: the declared markers type each recorded case, and the plain one none."""
    declared = load_handback_request()
    assert declared.reason_for(prompt) is reason
    assert declared.refused_reason(prompt, ("WEAK_OUTPUT: x",)) is None


def test_user_text_names_why() -> None:
    """AC4: the text shown to the user names files, a tool or the web."""
    assert "files" in EnumDelegationHandbackReason.NEEDS_FILES.user_text
    assert "tool" in EnumDelegationHandbackReason.NEEDS_TOOL.user_text
    assert "web" in EnumDelegationHandbackReason.NEEDS_WEB.user_text


def _receipt(result: dict[str, Any], prompt: str) -> Any:
    """What the caller reads: the skill handler's response over a port result."""
    return _response_from_result(
        ModelDelegateSkillRequest(
            prompt=prompt, task_type="document", source="claude-code"
        ),
        result,
        tenant_id=None,
        queue_wait_ms=0,
        execution_duration_ms=1,
        budget_evidence=None,
    )


@pytest.mark.usefixtures("_fixture_env")
@pytest.mark.parametrize(
    ("prompt", "reason"),
    [
        (FILES_PROMPT, EnumDelegationHandbackReason.NEEDS_FILES),
        (TOOL_PROMPT, EnumDelegationHandbackReason.NEEDS_TOOL),
        (WEB_PROMPT, EnumDelegationHandbackReason.NEEDS_WEB),
    ],
)
def test_caller_receipt_names_why_it_was_handed_back(
    tmp_path: Path, prompt: str, reason: EnumDelegationHandbackReason
) -> None:
    """AC4: the receipt the user reads says files, a tool or the web."""
    receipt = _receipt(_dispatch(_Declines(), tmp_path, prompt), prompt)

    assert receipt.error_message.startswith(RETURNED_TO_CALLER_MESSAGE)
    assert reason.user_text in receipt.error_message
    assert len(receipt.attempts) == 1


@pytest.mark.parametrize("stop_reason", [None, "non_retryable_quality_result"])
def test_caller_receipt_claims_no_hand_back_without_a_typed_reason(
    stop_reason: str | None,
) -> None:
    """AC4: a failed run the port did not type as a hand-back says no why."""
    result: dict[str, Any] = {
        "status": "failed",
        "attempts_count": 1,
        "attempts": [
            {
                "tier": "local",
                "backend_id": "b",
                "model_id": "m",
                "quality_gate_passed": False,
                "acceptance_decision": "terminate",
            }
        ],
        "terminal_failure_reason": stop_reason,
    }
    receipt = _receipt(result, PLAIN_PROMPT)

    assert receipt.error_message.startswith(RETURNED_TO_CALLER_MESSAGE)
    assert "handed back to Claude Code" not in receipt.error_message
