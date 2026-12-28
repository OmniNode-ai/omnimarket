# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ordered-credential failover inside one delegation request (OMN-27099).

``run_across_credentials`` drives one call per slot through the handler's own
single-call path, so the transport, error classification, quota observation and
cost recording are the ones every other call already uses. It decides only what
to do with each result:

* a credit, billing or auth refusal (401, 403, 402, or a 400 whose provider text
  names credit or billing): the next slot;
* a 429: the same slot once more, then the next slot;
* an absent credential (no value in the store for that name): the next slot; when
  EVERY slot is absent the request refuses ``credential_absent`` naming each
  slot's key (a store miss, never a local file fallback, no provider call);
* anything else (an outage, a bad request): returned as it is, because another
  key cannot change it;
* every slot refused: ``credentials_exhausted``, after one pass and no loop.

Slot numbers and outcomes are recorded; a key value never is.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.local_credential_refusal import (
    EnumLocalCredentialRefusalReason,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_credential_slot_attempt import (
    ModelCredentialSlotAttempt,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)

_CREDENTIAL_STATUSES = frozenset({401, 402, 403})
_CREDENTIAL_CLASSES = frozenset(
    {
        EnumDelegationFailureClass.PROVIDER_AUTH_FAILED,
        EnumDelegationFailureClass.PROVIDER_BILLING,
    }
)
_BILLING_WORDS = ("credit", "billing")
WORKSPACE_HEADER = "anthropic-workspace-id"


def _is_throttle(result: ModelLlmDelegationCallResult) -> bool:
    return (
        result.http_status == 429
        or result.failure_class is EnumDelegationFailureClass.RATE_LIMITED
    )


def _is_absent(result: ModelLlmDelegationCallResult) -> bool:
    refusal = result.credential_refusal
    return (
        refusal is not None
        and refusal.reason is EnumLocalCredentialRefusalReason.CREDENTIAL_ABSENT
    )


def _is_credential_refusal(result: ModelLlmDelegationCallResult) -> bool:
    if result.http_status in _CREDENTIAL_STATUSES:
        return True
    if result.failure_class in _CREDENTIAL_CLASSES:
        return True
    if result.http_status == 400:
        text = (result.error_message or "").lower()
        return any(word in text for word in _BILLING_WORDS)
    return False


def run_across_credentials(
    request: ModelLlmDelegationCallRequest,
    call_once: Callable[[ModelLlmDelegationCallRequest], ModelLlmDelegationCallResult],
) -> ModelLlmDelegationCallResult:
    """Try ``request.credential_refs`` in order; see the module docstring."""
    tried: list[ModelCredentialSlotAttempt] = []
    last: ModelLlmDelegationCallResult | None = None
    for slot, ref in enumerate(request.credential_refs, start=1):
        headers = dict(request.extra_headers)
        workspace = request.credential_workspace_ids.get(ref)
        if workspace:
            headers[WORKSPACE_HEADER] = workspace
        slot_request = request.model_copy(
            update={
                "secret_ref": ref,
                "api_key_env": None,
                "credential_refs": (),
                "credential_workspace_ids": {},
                "extra_headers": headers,
            }
        )
        for attempt in (1, 2):
            result = call_once(slot_request)
            last = result
            if result.success:
                tried.append(
                    ModelCredentialSlotAttempt(
                        slot=slot, outcome="answered", key_ref=ref
                    )
                )
                return result.model_copy(
                    update={
                        "credential_slot": slot,
                        "credential_slots_tried": tuple(tried),
                    }
                )
            if _is_throttle(result):
                tried.append(
                    ModelCredentialSlotAttempt(
                        slot=slot, outcome="rate_limited", http_status=429, key_ref=ref
                    )
                )
                if attempt == 1:
                    continue  # the same key, once more
                break
            if _is_absent(result):
                tried.append(
                    ModelCredentialSlotAttempt(slot=slot, outcome="absent", key_ref=ref)
                )
                break
            if _is_credential_refusal(result):
                tried.append(
                    ModelCredentialSlotAttempt(
                        slot=slot,
                        outcome="refused",
                        http_status=result.http_status,
                        key_ref=ref,
                    )
                )
                break
            tried.append(
                ModelCredentialSlotAttempt(
                    slot=slot,
                    outcome="failed",
                    http_status=result.http_status,
                    key_ref=ref,
                )
            )
            return result.model_copy(update={"credential_slots_tried": tuple(tried)})
    if tried and all(a.outcome == "absent" for a in tried):
        return _every_slot_absent(request, last, tried)
    summary = ", ".join(f"slot {a.slot} {a.outcome}" for a in tried) or "no slots"
    return (last or _empty(request)).model_copy(
        update={
            "success": False,
            "failure_class": EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED,
            "error_message": (
                f"credentials_exhausted: every credential of {request.provider} "
                f"was refused or absent ({summary}); add credit or a key, then "
                f"run again{_last_reason(last)}"
            ),
            "credential_refusal": None,
            "credential_slot": None,
            "credential_slots_tried": tuple(tried),
        }
    )


def _last_reason(last: ModelLlmDelegationCallResult | None) -> str:
    """The last slot's own refusal, when the spend limit refused it (OMN-27099)."""
    message = (last.error_message if last is not None else None) or ""
    return f"; {message}" if message.startswith("claude_credit_") else ""


def _empty(request: ModelLlmDelegationCallRequest) -> ModelLlmDelegationCallResult:
    return ModelLlmDelegationCallResult(
        request_id=request.request_id, success=False, endpoint_healthy=True
    )


def _every_slot_absent(
    request: ModelLlmDelegationCallRequest,
    last: ModelLlmDelegationCallResult | None,
    tried: list[ModelCredentialSlotAttempt],
) -> ModelLlmDelegationCallResult:
    """The store holds no value for any slot: ``credential_absent`` naming each key."""
    names = ", ".join(
        f"slot {a.slot} {request.credential_refs[a.slot - 1]}" for a in tried
    )
    base = last or _empty(request)
    return base.model_copy(
        update={
            "success": False,
            "error_message": (
                f"credential_absent: the secret store holds no value for {names}; "
                "register a value for each name in the store, then run again"
            ),
            "credential_slot": None,
            "credential_slots_tried": tuple(tried),
        }
    )


def slot_receipt_fields(
    credential_refs: Sequence[str], result: ModelLlmDelegationCallResult
) -> dict[str, object]:
    """The receipt's key-slot record: slot numbers and key NAMES, never a value.

    Empty for a call that ran on a single key. ``credential_slot_ref`` is the name of
    the slot that answered; ``credential_slots_tried`` names every slot in order. The name
    is the key that was tried, which the Claude credit setting may have chosen (OMN-27099).
    """
    if not result.credential_slots_tried:
        return {}
    ran = {a.slot: a.key_ref for a in result.credential_slots_tried if a.key_ref}

    def name(slot: int) -> str | None:
        if slot in ran:
            return ran[slot]
        return credential_refs[slot - 1] if 0 < slot <= len(credential_refs) else None

    return {
        "credential_slot": result.credential_slot,
        "credential_slot_ref": (
            name(result.credential_slot) if result.credential_slot else None
        ),
        "credential_slots_tried": [
            {"slot": a.slot, "ref": name(a.slot), "outcome": a.outcome}
            for a in result.credential_slots_tried
        ],
    }
