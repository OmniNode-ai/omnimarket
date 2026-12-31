# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation terminal of one harness or Claude API call (OMN-26220, OMN-27099).

Built in process by both delegation roads from the typed result of the call: a cost row
per attempt, and the run's own cost and tokens, which the delegate handler reads.
"""

from __future__ import annotations

from omnibase_core.models.delegation.wire import EnumDelegationTerminalFailureCause

from omnimarket.models.model_answer_limit_facts import ANSWER_LIMIT_WIRE_KEYS
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
    ModelHarnessBackendCallResult,
)


def _history_row(attempt: ModelHarnessAttemptRecord) -> dict[str, object]:
    return {
        "tier": attempt.tier,
        "backend_id": attempt.backend_id,
        "model_used": attempt.model_name or "",
        "acceptance_decision": "accept" if attempt.accepted else "climb",
        "cost_usd": float(attempt.cost_usd) if attempt.cost_usd is not None else 0.0,
        "usage_source": "measured" if attempt.cost_usd is not None else "unknown",
        "failure_reasons": list(attempt.gate_reasons),
        "tokens_in": attempt.tokens_in,
        "tokens_out": attempt.tokens_out,
        **attempt.model_dump(mode="json", include=set(ANSWER_LIMIT_WIRE_KEYS)),
    }


def _cause(attempt: ModelHarnessAttemptRecord) -> str:
    """The attempt's ``exit_cause``, with the closed token of each login leg that failed (OMN-22350)."""
    if not attempt.login_reasons:
        return attempt.exit_cause
    tokens = ", ".join(reason.value for reason in attempt.login_reasons)
    return f"{attempt.exit_cause} ({tokens})"


def _attempt_row(attempt: ModelHarnessAttemptRecord) -> dict[str, object]:
    """One attempt in the terminal's attempt shape; ``failure_class`` is its typed ``exit_cause``."""
    failed = attempt.exit_cause != "completed"
    return {
        **({} if attempt.host is None else {"host": attempt.host}),
        "tier": attempt.tier,
        "backend_id": attempt.backend_id,
        "model_id": attempt.model_name or "",
        "quality_gate_passed": attempt.accepted,
        "cost_usd": float(attempt.cost_usd) if attempt.cost_usd is not None else 0.0,
        # Without it an unpriced attempt reads as a measured zero (OMN-27099).
        "usage_source": "measured" if attempt.cost_usd is not None else "unknown",
        "acceptance_detail": ""
        if attempt.account is None
        else f"claude account {attempt.account}",
        "failure_class": attempt.exit_cause if failed else None,
        "error_message": _cause(attempt) if failed else "",
        **attempt.model_dump(mode="json", include=set(ANSWER_LIMIT_WIRE_KEYS)),
    }


def _terminal(result: ModelHarnessBackendCallResult) -> dict[str, object]:
    """The runtime port's terminal dict for one harness call, with a cost row per attempt."""
    answer: dict[str, object] = {
        "status": "completed" if result.ok else "failed",
        "correlation_id": str(result.request_id),
        "content": result.content,
        "model_name": result.model_name or "",
        "provider": result.backend_id or "",
        "quality_gate_passed": result.ok,
        "escalation_history": [_history_row(a) for a in result.attempts],
        "attempts_count": len(result.attempts),
        "attempts": [_attempt_row(a) for a in result.attempts],
        # OMN-27099: the delegate handler reads the run's figures, not the rows'.
        **_run_totals(result.attempts),
        **result.model_dump(mode="json", include=set(ANSWER_LIMIT_WIRE_KEYS)),
    }
    if not result.ok:
        if not result.attempts:
            # Nothing ran, so no rung failed: the response model admits a zero count only for this cause (OMN-28300).
            answer["terminal_failure_cause"] = (
                EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH.value
            )
        refusals = "; ".join(
            f"{r.tier}: {', '.join(x.value for x in r.refusals)}"
            for r in result.refused_rungs
        )
        # Enum tokens only: the runner detail names credentials and secrets, so the
        # error sanitizer blanks it and the cause is lost (OMN-26219). A call that ran
        # states the typed status, per-attempt cause and refusals; the detail rides only
        # when no attempt ran (an admission refusal, whose detail is the handler's own).
        causes = ", ".join(f"{a.tier}: {_cause(a)}" for a in result.attempts)
        answer["error_message"] = "; ".join(
            part
            for part in (
                f"harness call {result.status}",
                causes,
                "" if result.attempts else result.detail,
                refusals,
            )
            if part
        )
    return answer


def _run_totals(attempts: tuple[ModelHarnessAttemptRecord, ...]) -> dict[str, object]:
    """Totals of one run over all its attempts; an unknown figure is left out."""
    cost_total = None
    input_total = None
    output_total = None

    for attempt in attempts:
        if attempt.cost_usd is not None:
            if cost_total is None:
                cost_total = attempt.cost_usd
            else:
                cost_total += attempt.cost_usd
        if attempt.tokens_in is not None:
            if input_total is None:
                input_total = attempt.tokens_in
            else:
                input_total += attempt.tokens_in
        if attempt.tokens_out is not None:
            if output_total is None:
                output_total = attempt.tokens_out
            else:
                output_total += attempt.tokens_out

    result: dict[str, object] = {}
    if cost_total is not None:
        result["cost_usd"] = float(cost_total)
    if input_total is not None:
        result["input_tokens"] = input_total
    if output_total is not None:
        result["output_tokens"] = output_total
    if input_total is not None or output_total is not None:
        result["total_tokens"] = (input_total or 0) + (output_total or 0)
    return result


class HandlerHarnessTerminal:
    """One harness call's result in the shape the delegate handler reads."""

    def handle(self, request: ModelHarnessBackendCallResult) -> dict[str, object]:
        return _terminal(request)


__all__ = ["HandlerHarnessTerminal"]
