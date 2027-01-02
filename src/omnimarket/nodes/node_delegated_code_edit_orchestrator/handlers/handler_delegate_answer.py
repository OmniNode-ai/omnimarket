# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether one delegate run's answer may change the worktree (OMN-28661)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Literal, cast

from omnibase_core.models.delegation.wire import EnumQualityScoreComparison

from omnimarket.handlers import delegate_retry_cause as retry_causes
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
    declares_failed_acceptance,
    failed_acceptance_reason,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.delegate_run_receipt import (
    DelegateReceipt,
    read_delegate_receipt,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.pin_receipt import (
    DelegateRun,
    delegate_terminal,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.turn_protocol import (
    parse_turn_reply,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegate_answer import (
    ModelDelegateAnswerRequest,
    ModelDelegateAnswerVerdict,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    ModelDelegatePin,
    ModelTurnReply,
    bound_error,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    DelegateCallLostError,
    DelegatePinViolationError,
)


class HandlerDelegateAnswer:
    """One pure decision over one snapshot of a delegate run."""

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    def handle(self, request: ModelDelegateAnswerRequest) -> ModelDelegateAnswerVerdict:
        return judge_delegate_answer(request)


def _names(value: object) -> list[str]:
    """The check names of one receipt list field; a value of another shape names none."""
    return [str(item) for item in value] if isinstance(value, (list, tuple)) else []


def turn_reply(
    request: ModelDelegateAnswerRequest,
    receipt: DelegateReceipt,
    stderr: str,
    pinned: bool,
) -> tuple[ModelTurnReply, str]:
    """The turn's reply and its retry cause, for a run whose identity is verified.

    ``request`` is the one snapshot of the run. An answer the decision refuses
    is an answered, unusable reply: it carries no actions, its reason is in
    ``raw_text`` and ``invalid_reason``, and its token counts are kept.
    """
    verdict = judge_delegate_answer(request)
    text = request.result_bytes.decode("utf-8", "replace")
    cut_off = receipt.retry_cause == retry_causes.TIMED_OUT_CAUSE
    # A run past its time limit can leave part of its answer: never read it.
    cut_text = cut_off and bool(text)
    reply = ModelTurnReply(
        run_id=request.run_id,
        correlation_id=request.correlation_id,
        ok=False,
        tokens_in=receipt.tokens_in,
        tokens_out=receipt.tokens_out,
        model=receipt.model,
        model_revision=receipt.model_revision,
        backend_id=receipt.backend_id,
        cut_off=cut_off,
        refused_by=verdict.refused_by,
    )
    if cut_text or not text:
        reason = (
            f"onex delegate exited {request.exit_code}: {stderr.rstrip()}"
            if request.exit_code != 0
            else f"onex delegate run {request.run_id} returned no result text"
        )
        if cut_text:
            reason = f"onex delegate run {request.run_id} passed its time limit"
        if receipt.failure:
            reason += f" | receipt: {receipt.failure}"
        # A pinned run whose answer a gate refused is the model's unusable
        # reply: it is fed back for another turn, not counted as a delegate
        # that never answered (the loop reads raw_text to tell the two apart).
        refused = receipt.vetoed and pinned
        update: dict[str, object] = {
            "raw_text": bound_error(reason) if refused else "",
            "invalid_reason": bound_error(reason),
        }
        return reply.model_copy(update=update), "" if cut_text else receipt.retry_cause
    if not verdict.acts:
        reason = bound_error(
            f"onex delegate run {request.run_id} answer not used: {verdict.reason}"
        )
        update = {"raw_text": reason, "invalid_reason": reason}
        return reply.model_copy(update=update), ""
    actions, problem = parse_turn_reply(verdict.text)
    update = {
        "ok": not problem,
        "actions": actions,
        "invalid_reason": problem,
        "raw_text": verdict.text[:200_000],
    }
    return reply.model_copy(update=update), ""


def left_the_pin(
    pin: ModelDelegatePin,
    violation: str,
    run: DelegateRun,
    earlier: ModelTurnReply | None,
) -> DelegatePinViolationError:
    """The hard failure of a call the pin did not serve, holding that call and the one it repeated (OMN-28875).

    A run whose identity is not verified gives no run id, no model and no tokens, as in every other reply.
    """
    error = DelegatePinViolationError(
        f"turn pinned to backend {pin.backend_id!r} on host {pin.host} was not served there: {violation} "
        f"(delegate run {run.run_id or '?'})"
    )
    receipt = (
        DelegateReceipt() if run.problem else read_delegate_receipt(run.receipt_text)
    )
    error.reply = ModelTurnReply(
        run_id="" if run.problem else run.run_id,
        correlation_id="" if run.problem else run.correlation_id,
        ok=False,
        invalid_reason=bound_error(str(error)),
        tokens_in=receipt.tokens_in,
        tokens_out=receipt.tokens_out,
        model=receipt.model,
        model_revision=receipt.model_revision,
        backend_id=receipt.backend_id,
        cut_off=receipt.retry_cause == retry_causes.TIMED_OUT_CAUSE,
        retried=earlier,
    )
    return error


def asked_call(
    attempt: Callable[[], tuple[ModelTurnReply, str]],
    earlier: ModelTurnReply | None = None,
) -> tuple[ModelTurnReply, str]:
    """One started call and its retry cause; an error in it becomes a lost call, which keeps its place (OMN-28875)."""
    try:
        return attempt()
    except DelegatePinViolationError:
        raise
    except Exception as exc:
        lost = DelegateCallLostError(str(exc))
        lost.reply = ModelTurnReply(
            run_id="",
            ok=False,
            invalid_reason=bound_error(f"{type(exc).__name__}: {exc}"),
            retried=earlier,
        )
        raise lost from exc


def retried_reply(
    attempt: Callable[[], tuple[ModelTurnReply, str]],
    earlier: ModelTurnReply,
    retry_cause: str,
) -> ModelTurnReply:
    """The in-process retry of a deployed-lane call, holding the call it repeats."""
    retry = asked_call(attempt, earlier)[0].after(earlier)
    if retry.ok:
        return retry
    reason = (
        f"deployed-lane {retry_cause} (run {earlier.run_id or '?'}); "
        f"in-process retry: {retry.invalid_reason}"
    )
    return retry.model_copy(update={"invalid_reason": bound_error(reason)})


def judge_delegate_answer(
    request: ModelDelegateAnswerRequest,
) -> ModelDelegateAnswerVerdict:
    try:
        receipt = json.loads(request.receipt_text)
    except (ValueError, RecursionError):
        return ModelDelegateAnswerVerdict(
            acts=False, reason="the receipt is unreadable"
        )
    if not isinstance(receipt, dict):
        return ModelDelegateAnswerVerdict(
            acts=False, reason="the receipt is unreadable"
        )
    envelope = receipt.get("receipt")
    if not isinstance(envelope, dict):
        envelope = {}
    result = envelope.get("result")
    if not isinstance(result, dict):
        result = {}
    terminal = delegate_terminal(result)
    score_value = terminal.get("score_vs_required_bar")
    # Only the four fields the acceptance check reads; the rest of the terminal
    # may carry keys a newer producer added, which validation would refuse.
    acceptance: dict[str, Any] = {
        "quality_gate_passed": bool(terminal.get("quality_gate_passed")),
        "failed_acceptance_criteria": tuple(
            _names(terminal.get("failed_acceptance_criteria"))
        ),
        "quality_gates_failed": _names(terminal.get("quality_gates_failed")),
        "score_vs_required_bar": (
            EnumQualityScoreComparison(score_value)
            if score_value == "below_bar"
            else None
        ),
    }
    response = ModelDelegateSkillResponse.model_construct(**acceptance)
    if declares_failed_acceptance(response):
        refused_by = tuple(
            dict.fromkeys(
                [*response.failed_acceptance_criteria, *response.quality_gates_failed]
            )
        ) or (failed_acceptance_reason(response),)
    else:
        refused_by = ()
    if request.exit_code != 0:
        return ModelDelegateAnswerVerdict(
            acts=False,
            reason=f"the delegate run exited {request.exit_code}",
            refused_by=refused_by,
        )
    terminal_payload = result.get("terminal_payload")
    handler_result = result.get("handler_result")
    candidates: list[object] = [result, terminal_payload]
    if isinstance(terminal_payload, dict):
        candidates.append(terminal_payload.get("payload"))
    candidates.append(handler_result)
    if isinstance(handler_result, dict):
        candidates.append(handler_result.get("payload"))
    carriers = [cast("dict[str, object]", c) for c in candidates if isinstance(c, dict)]
    for value in [receipt.get("run_id"), envelope.get("run_id")]:
        if value is not None and value != request.run_id:
            return ModelDelegateAnswerVerdict(
                acts=False,
                reason="the receipt names another run",
                refused_by=refused_by,
            )
    for carrier in carriers:
        value = carrier.get("run_id")
        if value is not None and value != request.run_id:
            return ModelDelegateAnswerVerdict(
                acts=False,
                reason="the receipt names another run",
                refused_by=refused_by,
            )
    expected = request.correlation_id or str(receipt.get("correlation_id") or "")
    correlation_values: list[object] = [
        receipt.get("correlation_id"),
        envelope.get("correlation_id"),
        result.get("wire_correlation_id"),
    ]
    for carrier in carriers:
        correlation_values.append(carrier.get("correlation_id"))
    for value in correlation_values:
        if value is not None and value != expected:
            return ModelDelegateAnswerVerdict(
                acts=False,
                reason="the receipt names another correlation id",
                refused_by=refused_by,
            )
    graded: list[str] = []
    for carrier in carriers:
        if "response" in carrier and isinstance(carrier["response"], str):
            graded.append(carrier["response"])
    if not graded:
        return ModelDelegateAnswerVerdict(
            acts=False,
            reason="the receipt has no graded response",
            refused_by=refused_by,
        )
    if any(value != graded[0] for value in graded):
        return ModelDelegateAnswerVerdict(
            acts=False,
            reason="the carriers hold different graded responses",
            refused_by=refused_by,
        )
    try:
        text = request.result_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return ModelDelegateAnswerVerdict(
            acts=False,
            reason="the answer is not valid UTF-8",
            refused_by=refused_by,
        )
    if text != graded[0]:
        return ModelDelegateAnswerVerdict(
            acts=False,
            reason="the answer text is not the graded response",
            refused_by=refused_by,
        )
    return ModelDelegateAnswerVerdict(acts=True, text=text, refused_by=refused_by)


__all__ = [
    "HandlerDelegateAnswer",
    "judge_delegate_answer",
    "turn_reply",
]
