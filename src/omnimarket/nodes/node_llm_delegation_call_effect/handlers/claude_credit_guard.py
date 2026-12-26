# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stop in front of every call on the operator's own Claude API keys (OMN-27099).

``ClaudeCreditGuard.run`` stands between the delegation call effect and the provider. A
call on a house Claude key is reserved at its worst cost in the one shared budget
authority (``node_claude_review_budget_admission_effect``), sent only on a granted
reservation, and settled at the provider's measured usage. The limits, the accounts and
the counter's waits come from the ``claude_api_credits`` setting.

It refuses, and sends nothing, when the limit of the key's account would be passed
(``provider_billing``, so an ordered request goes on to the next account), when the model
has no price, when the request holds an option that can add a charge the price does not
state, and when the setting or the counter cannot be read. A call whose outcome is not
known keeps its worst cost on the counter: the counter can read high, never low.

A customer's key is not counted and does not need the setting. A process that finds no
``claude_api_credits`` setting makes no call on a house key: it cannot know the limit.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.container.container_claude_credit import (
    Admission,
    AdmissionFactory,
    shared_admission,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.handlers.routing.claude_api_credits import (
    CreditsReader,
    load_claude_api_credits,
)
from omnimarket.handlers.routing.input_token_bound import WRAPPER_MARGIN_TOKENS
from omnimarket.models.claude_review_budget.model_claude_review_usage import (
    ModelClaudeReviewUsage,
)
from omnimarket.models.claude_review_budget.model_review_budget_admission import (
    ModelReviewBudgetCommand,
    ModelReviewBudgetDecision,
    ModelReviewBudgetQuote,
    ModelReviewInputBlock,
)
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    CREDIT_PERSONA,
    OVERLAY_ID,
    is_house_claude_ref,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    anthropic_messages,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)

logger = logging.getLogger(__name__)

#: Every refusal of this guard starts with this, then its kind and the reason.
GUARD_PREFIX = "claude_credit_"
LIMIT_REFUSAL = f"{GUARD_PREFIX}limit"
UNAVAILABLE_REFUSAL = f"{GUARD_PREFIX}counter_unavailable"
UNBOUNDED_REFUSAL = f"{GUARD_PREFIX}cost_not_bounded"
_NOT_SET = f"the {OVERLAY_ID} setting is not set"

# The request fields whose cost the token prices state. Anything else (a faster service, a
# region, a tool the provider runs and bills) can add a charge, so it is not sent.
_NATIVE_FIELDS = frozenset(
    {
        "model",
        "max_tokens",
        "messages",
        "system",
        "temperature",
        "tools",
        "tool_choice",
        "thinking",
        "output_config",
        "stop_sequences",
        "metadata",
    }
)
_CHAT_OPTIONS = frozenset({"thinking", "reasoning_effort", "stop"})

Post = Callable[[], ModelLlmDelegationCallResult]


def _cache_ttl(node: object) -> Literal["uncached", "5m", "1h"]:
    """The dearest cache write anywhere in the body."""
    found: Literal["uncached", "5m", "1h"] = "uncached"
    if isinstance(node, Mapping):
        control = node.get("cache_control")
        if isinstance(control, Mapping):
            found = "1h" if control.get("ttl") == "1h" else "5m"
        children: list[object] = list(node.values())
    elif isinstance(node, list | tuple):
        children = list(node)
    else:
        return found
    seen = {found, *(_cache_ttl(child) for child in children)}
    return "1h" if "1h" in seen else "5m" if "5m" in seen else "uncached"


def worst_case_quote(
    request: ModelLlmDelegationCallRequest,
) -> ModelReviewBudgetQuote | str:
    """The most ``request`` can cost, or why that cannot be stated.

    A token is at least one byte, so the bytes of the body, plus a margin for the words
    the provider adds for tools, are never fewer than the tokens it meters.
    """
    if request.inference_protocol == "anthropic_messages":
        body = anthropic_messages.build_messages_payload(request)
        extra = sorted(set(body) - _NATIVE_FIELDS)
        tools = body.get("tools") or []
        if any(
            not isinstance(tool, Mapping) or tool.get("type", "custom") != "custom"
            for tool in tools
        ):
            extra.append("a tool the provider runs")
    else:
        extra = sorted(set(request.provider_request_options) - _CHAT_OPTIONS)
        body = {
            "model": request.model_id,
            "max_tokens": request.max_tokens,
            "messages": [request.system_prompt, request.prompt],
            "options": [request.provider_request_options, request.response_format],
        }
    max_tokens = body["max_tokens"]
    if body["model"] != request.model_id:
        extra.append("another model")
    if not isinstance(max_tokens, int) or max_tokens < 1:
        extra.append("max_tokens")
    if extra:
        return ", ".join(extra)
    tokens = len(json.dumps(body, default=str).encode()) + WRAPPER_MARGIN_TOKENS
    return ModelReviewBudgetQuote(
        model_id=request.model_id,
        blocks=(ModelReviewInputBlock(tokens=tokens, cache_ttl=_cache_ttl(body)),),
        max_tokens=max_tokens,
    )


def measured_usage(
    result: ModelLlmDelegationCallResult, call_id: UUID, account: str, model_id: str
) -> ModelClaudeReviewUsage:
    """The provider's own token counts of one answered call."""
    cached = result.cache_creation_input_tokens + result.cache_read_input_tokens
    return ModelClaudeReviewUsage(
        call_id=call_id,
        api_key_ref=account,
        model_id=model_id,
        observed_at=datetime.now(UTC),
        input_tokens=max(0, result.tokens_in - cached),
        cache_creation_input_tokens=result.cache_creation_input_tokens,
        cache_creation_1h_input_tokens=result.cache_creation_1h_input_tokens,
        cache_read_input_tokens=result.cache_read_input_tokens,
        output_tokens=result.tokens_out,
    )


def _zero_charge(result: ModelLlmDelegationCallResult) -> str | None:
    """Why a failed call cost nothing, or None when that is not known."""
    status = result.http_status
    if status is not None and (400 <= status < 500 or status == 529):
        return f"provider_http_{status}"
    if result.credential_refusal is not None:
        return "no_key_value_so_nothing_was_sent"
    return None


class ClaudeCreditGuard:
    """Reserve, send, settle: one call on a house Claude key."""

    def __init__(
        self,
        *,
        credits: CreditsReader = load_claude_api_credits,
        admission: AdmissionFactory = shared_admission,
    ) -> None:
        self._credits = credits
        self._admission = admission

    def on_declared_accounts(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallRequest | ModelLlmDelegationCallResult:
        """An ordered request on house Claude keys, on the setting's accounts in their order.

        The setting is the one list of the operator's keys, so a backend row that still names
        other slots spends the same accounts. Such a request is the operator's by construction,
        so with no readable setting it is refused and nothing is sent.
        """
        if not all(is_house_claude_ref(ref) for ref in request.credential_refs):
            return request
        try:
            keys = self._credits().ordered_keys()
        except NodeOverlayNotFoundError:
            return self._unavailable(request, _NOT_SET)
        except Exception as exc:
            return self._unavailable(request, f"{OVERLAY_ID}: {type(exc).__name__}")
        if not keys:
            return self._unavailable(request, f"{OVERLAY_ID} names no account")
        return request.model_copy(
            update={
                "credential_refs": tuple(k.key_ref for k in keys),
                "credential_workspace_ids": {
                    k.key_ref: k.workspace_id
                    for k in keys
                    if k.workspace_id is not None
                },
            }
        )

    def run(
        self,
        request: ModelLlmDelegationCallRequest,
        post: Post,
    ) -> ModelLlmDelegationCallResult:
        """``post()``'s result, or a refusal with nothing sent."""
        key_ref = request.secret_ref
        if not is_house_claude_ref(key_ref):
            return post()
        try:
            credits = self._credits()
            policy_version = credits.policy().version
        except NodeOverlayNotFoundError:
            return self._unavailable(request, _NOT_SET)
        except Exception as exc:  # an unreadable limit is a refusal, never a pass
            return self._unavailable(request, f"{OVERLAY_ID}: {type(exc).__name__}")
        account = credits.account_of(key_ref)
        if account is None:
            return self._refusal(
                request,
                EnumDelegationFailureClass.PROVIDER_BILLING,
                f"{LIMIT_REFUSAL}: this call's key is in no account of {OVERLAY_ID}",
            )
        quote = worst_case_quote(request)
        if isinstance(quote, str):
            return self._refusal(
                request,
                EnumDelegationFailureClass.PRICING_UNKNOWN,
                f"{UNBOUNDED_REFUSAL}: {quote}",
            )
        command = ModelReviewBudgetCommand(
            operation="reserve",
            call_id=uuid4(),
            api_key_ref=account,
            model_id=request.model_id,
            persona_id=CREDIT_PERSONA,
            policy_version=policy_version,
            quote=quote,
        )
        try:
            admit = self._admission(credits)
            decision = admit(command)
            if decision.admitted:
                decision = admit(self._then(command, "started"))
        except Exception as exc:  # no counter, no call
            return self._unavailable(request, f"{type(exc).__name__}")
        if not decision.admitted:
            return self._not_admitted(request, account, decision)
        result = post()
        self._close(admit, command, account, request, result)
        return result

    @staticmethod
    def _then(
        command: ModelReviewBudgetCommand,
        operation: Literal["started", "settle", "release"],
        **fields: object,
    ) -> ModelReviewBudgetCommand:
        return command.model_copy(
            update={"operation": operation, "quote": None, **fields}
        )

    def _close(
        self,
        admit: Admission,
        command: ModelReviewBudgetCommand,
        account: str,
        request: ModelLlmDelegationCallRequest,
        result: ModelLlmDelegationCallResult,
    ) -> None:
        """Replace the reservation by what is known of the call's cost."""
        evidence = None if result.success else _zero_charge(result)
        if evidence is not None:
            closing = self._then(command, "release", zero_charge_evidence=evidence)
        elif result.tokens_out > 0:
            closing = self._then(
                command,
                "settle",
                usage=measured_usage(
                    result, command.call_id, account, request.model_id
                ),
            )
        else:
            logger.warning(
                "claude credit: the cost of a call on %s is not known; its worst cost stays counted",
                account,
            )
            return
        try:
            admit(closing)
        except Exception as exc:  # the answer is good; the reservation stays counted
            logger.error(
                "claude credit: a call on %s was not settled (%s); its worst cost stays counted",
                account,
                type(exc).__name__,
            )

    def _not_admitted(
        self,
        request: ModelLlmDelegationCallRequest,
        account: str,
        decision: ModelReviewBudgetDecision,
    ) -> ModelLlmDelegationCallResult:
        if decision.reason == "model_not_priced":
            return self._refusal(
                request,
                EnumDelegationFailureClass.PRICING_UNKNOWN,
                f"{UNBOUNDED_REFUSAL}: {request.model_id} has no price",
            )
        if decision.reason in {"key_day_limit", "key_limit", "aggregate_limit"}:
            what = "month" if decision.reason != "key_day_limit" else "day"
            spent = (
                decision.key_day_committed_usd
                if what == "day"
                else decision.key_committed_usd
            )
            return self._refusal(
                request,
                EnumDelegationFailureClass.PROVIDER_BILLING,
                f"{LIMIT_REFUSAL}: account {account} has {spent:.2f} USD spent or reserved "
                f"this {what}, and this call could pass its limit ({decision.reason})",
            )
        return self._unavailable(request, decision.reason)

    def _unavailable(
        self, request: ModelLlmDelegationCallRequest, why: str
    ) -> ModelLlmDelegationCallResult:
        return self._refusal(
            request,
            EnumDelegationFailureClass.MODEL_UNAVAILABLE,
            f"{UNAVAILABLE_REFUSAL}: {why}; no Claude API call is made without the counter",
        )

    @staticmethod
    def _refusal(
        request: ModelLlmDelegationCallRequest,
        failure_class: EnumDelegationFailureClass,
        message: str,
    ) -> ModelLlmDelegationCallResult:
        logger.warning("%s", message)
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=False,
            failure_class=failure_class,
            error_message=message,
            endpoint_healthy=True,
        )


__all__ = [
    "GUARD_PREFIX",
    "LIMIT_REFUSAL",
    "UNAVAILABLE_REFUSAL",
    "UNBOUNDED_REFUSAL",
    "ClaudeCreditGuard",
    "measured_usage",
    "worst_case_quote",
]
