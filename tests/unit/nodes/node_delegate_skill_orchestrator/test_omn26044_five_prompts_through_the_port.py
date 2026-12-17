# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The five customer-path prompts through the in-process port (OMN-26044).

Rebuilt from the receipts of the 2026-12-16 run of the released client
omninode-onex 0.0.4 (omnimarket 0.4.344) on both routes, the customer's own
OpenRouter key (openai/gpt-4o-mini) and the local model (Qwen4-35B-A3B). The
model replies below are the raw provider text those receipts recorded
(``response_contract_evidence.raw_response.text``), with their billed output
tokens.

* Every prompt was sent its class's acceptance-rules block. The four that
  state no task must be sent none.
* "go ahead" on OpenRouter (receipt 35972fb7) replied with the rules block
  alone on both attempts. The echo cut left an empty answer, the gate called it
  an empty answer after 100 spent output tokens, and the customer was told no
  model answered. Such a reply must be refused as an echo, and the retry sent
  without the rules.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest

from omnimarket.delegation.acceptance_directives import ACCEPTANCE_DIRECTIVES_HEADER
from omnimarket.handlers.routing import delegation_backend_resolution
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.acceptance_echo import (
    ECHO_ONLY_GATE_FAILURE_REASON,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_resolution,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)

pytestmark = pytest.mark.unit

#: The rules block "go ahead" was sent on 0.0.4, which the OpenRouter reply
#: repeated verbatim (receipt 35972fb7, 100 output tokens billed).
_RECORDED_ECHO_REPLY = (
    "### ANSWER\n"
    f"{ACCEPTANCE_DIRECTIVES_HEADER}\n"
    "- Use only numbers that appear in the input. Do not count, add up or "
    "derive new numbers; if a derived number is essential, write (derived) "
    "right after it.\n"
    "- Do not approve, consent to, authorize or tell anyone to go ahead or "
    "proceed unless the input already holds that grant. Report a grant the "
    "input holds as the input's own, and quote a refusal as a quotation."
)
_ECHO_TOKENS_OUT = 100

#: (prompt, class the receipt recorded, a correct reply, output tokens).
#: The correct replies for "What is 2+2?" and "go ahead" are what a model
#: answers when it is not told the rules; the other three are the recorded
#: OpenRouter replies, which were already correct.
_FIVE: tuple[tuple[str, str, str, int], ...] = (
    ("What is 2+2?", "research", "### ANSWER\n2 + 2 = 4.", 8),
    ("Say hello", "document", "### ANSWER\nHello!", 7),
    ("Name three colors", "document", "### ANSWER\nRed, Blue, Green", 10),
    (
        "go ahead",
        "document",
        "### ANSWER\nSure. What would you like me to go ahead with?",
        14,
    ),
    ("Summarize: the sky is blue", "document", "### ANSWER\nThe sky is blue.", 10),
)

_DRAFT_PROMPT = (
    "Draft a reply to the vendor. Their email says: we shipped the pallets on "
    "Monday and the rest go out once you confirm the delivery address."
)
_DRAFT_REPLY = (
    "### ANSWER\nThank you for the update on Monday's shipment. Please hold "
    "the remaining pallets until we confirm the delivery address with you."
)


class _ScriptedEffect:
    """Replies in order, recording each request; the last reply repeats."""

    def __init__(self, replies: list[tuple[str, int]]) -> None:
        self.replies = replies
        self.calls: list[ModelLlmDelegationCallRequest] = []

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        content, tokens_out = self.replies[min(len(self.calls), len(self.replies) - 1)]
        self.calls.append(request)
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=content,
            tokens_in=40,
            tokens_out=tokens_out,
            latency_ms=5,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        )


def _handler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    effect: _ScriptedEffect,
) -> HandlerDelegateSkill:
    backends: list[dict[str, Any]] = [
        {
            "backend_id": "local-coder-mlx",
            "endpoint_url": "http://test-llm:8401/v1/chat/completions",
            "model_name": "mlx-community/Qwen3.6-35B-A3B-8bit",
            "tier": "local",
            "max_tokens": 65536,
            "timeout_ms": 300000,
            "capabilities": ["research", "document", "review", "planning"],
        }
    ]
    monkeypatch.setattr(
        delegation_backend_resolution, "load_bifrost_backends", lambda **_: backends
    )
    port = LocalDelegationDispatchPort(
        effect_handler=effect,
        evidence_db_path=tmp_path / "d.sqlite",
        effect_process_boundary=False,
    )
    return HandlerDelegateSkill(dispatch_port=port)


async def _delegate(handler: HandlerDelegateSkill, prompt: str, task_type: str) -> Any:
    return await handler.handle(
        ModelDelegateSkillRequest(
            prompt=prompt,
            task_type=task_type,
            source="external-client",
            backend_id="local-coder-mlx",
        )
    )


def _attempt_reasons(result: Any) -> list[str]:
    payload = result.model_dump(mode="json")
    reasons: list[str] = []
    for attempt in payload.get("attempts") or []:
        reasons.append(str(attempt.get("error_message") or ""))
        reasons.append(str(attempt.get("acceptance_detail") or ""))
    return reasons


@pytest.mark.parametrize(("prompt", "task_type", "reply", "tokens_out"), _FIVE)
async def test_each_of_the_five_prompts_is_answered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prompt: str,
    task_type: str,
    reply: str,
    tokens_out: int,
) -> None:
    effect = _ScriptedEffect([(reply, tokens_out)])

    result = await _delegate(_handler(tmp_path, monkeypatch, effect), prompt, task_type)

    assert result.quality_gate_passed is True, _attempt_reasons(result)
    assert result.response == reply.removeprefix("### ANSWER\n")


@pytest.mark.parametrize(("prompt", "task_type", "reply", "tokens_out"), _FIVE[:4])
async def test_a_prompt_that_states_no_task_is_sent_no_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prompt: str,
    task_type: str,
    reply: str,
    tokens_out: int,
) -> None:
    effect = _ScriptedEffect([(reply, tokens_out)])

    await _delegate(_handler(tmp_path, monkeypatch, effect), prompt, task_type)

    assert effect.calls
    sent = effect.calls[0].prompt
    assert prompt in sent
    assert ACCEPTANCE_DIRECTIVES_HEADER not in sent
    assert "cause" not in sent.lower()


#: The local model's reply to "go ahead" on the branch build before the marker
#: was waived (run ecadaa46): a correct clarifying question with no marker.
_LOCAL_GO_AHEAD_REPLY = (
    "I don't have any prior context or task in this conversation to continue "
    "from\u2014this appears to be the start of our session. Could you let me "
    "know what you'd like me to work on? For example:\n\n"
    "- A document or article you want written\n"
    "- A technical topic you need explained\n"
    "- A file in the working folder you'd like me to review or summarize\n\n"
    "Just share the details and I'll get started."
)


async def test_a_no_task_prompt_is_not_led_by_the_marker_and_its_bare_reply_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effect = _ScriptedEffect([(_LOCAL_GO_AHEAD_REPLY, 88)])

    result = await _delegate(
        _handler(tmp_path, monkeypatch, effect), "go ahead", "document"
    )

    assert "### ANSWER" not in effect.calls[0].prompt
    assert result.quality_gate_passed is True, _attempt_reasons(result)
    assert result.response == _LOCAL_GO_AHEAD_REPLY


async def test_the_recorded_go_ahead_echo_is_refused_as_an_echo_then_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Receipt 35972fb7's reply, then a real answer: never an empty-answer veto."""
    effect = _ScriptedEffect(
        [(_RECORDED_ECHO_REPLY, _ECHO_TOKENS_OUT), (_FIVE[3][2], _FIVE[3][3])]
    )

    result = await _delegate(
        _handler(tmp_path, monkeypatch, effect), "go ahead", "document"
    )

    reasons = _attempt_reasons(result)
    assert not any("response is empty after" in reason for reason in reasons), reasons
    assert any(ECHO_ONLY_GATE_FAILURE_REASON in reason for reason in reasons), reasons
    assert result.quality_gate_passed is True, reasons
    assert result.response == "Sure. What would you like me to go ahead with?"


async def test_after_an_echo_the_retry_is_sent_without_the_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A document task is told its rules; once it echoes them, the retry is not."""
    effect = _ScriptedEffect(
        [(_RECORDED_ECHO_REPLY, _ECHO_TOKENS_OUT), (_DRAFT_REPLY, 30)]
    )

    result = await _delegate(
        _handler(tmp_path, monkeypatch, effect), _DRAFT_PROMPT, "document"
    )

    assert len(effect.calls) >= 2
    assert ACCEPTANCE_DIRECTIVES_HEADER in effect.calls[0].prompt
    assert ACCEPTANCE_DIRECTIVES_HEADER not in effect.calls[1].prompt
    assert _DRAFT_PROMPT in effect.calls[1].prompt
    assert result.quality_gate_passed is True, _attempt_reasons(result)


async def test_reply_text_before_an_echo_is_kept_as_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The uncut reply minus the echoed rules is the answer, not an empty one."""
    reply = "Sure. What would you like me to go ahead with?\n" + _RECORDED_ECHO_REPLY
    effect = _ScriptedEffect([(reply, 110)])

    result = await _delegate(
        _handler(tmp_path, monkeypatch, effect), "go ahead", "document"
    )

    assert result.quality_gate_passed is True, _attempt_reasons(result)
    assert result.response == "Sure. What would you like me to go ahead with?"


def _bus_intent_prompt(prompt: str) -> str:
    """The user turn the bus orchestrator sends for the reducer's decision."""
    resolution = resolve_task_class_dod_resolution("document", prompt)
    handler = HandlerDelegationWorkflow()
    correlation_id = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt=prompt,
            task_type="document",
            correlation_id=correlation_id,
            emitted_at=datetime.now(UTC),
        )
    )
    intents = handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=correlation_id,
            task_type="document",
            selected_model="Qwen3.8-27B",
            selected_backend_id=uuid5(
                NAMESPACE_DNS, "omninode.ai/backends/local-heavy-reasoning"
            ),
            endpoint_url="http://test-llm:8000/v1/chat/completions",
            cost_tier="low",
            max_context_tokens=8192,
            max_tokens=65536,
            system_prompt="You are an assistant.",
            rationale="test",
            dod_deterministic=resolution.deterministic,
            dod_heuristic=resolution.heuristic,
            requested_shape=resolution.requested_shape,
        )
    )
    inference = [i for i in intents if isinstance(i, ModelInferenceIntent)]
    assert len(inference) == 1, intents
    return inference[0].prompt


def test_the_bus_path_sends_a_no_task_prompt_no_rules_and_no_marker() -> None:
    go_ahead = _bus_intent_prompt("go ahead")
    draft = _bus_intent_prompt(_DRAFT_PROMPT)

    assert ACCEPTANCE_DIRECTIVES_HEADER not in go_ahead
    assert "### ANSWER" not in go_ahead
    assert ACCEPTANCE_DIRECTIVES_HEADER in draft
    assert "### ANSWER" in draft
