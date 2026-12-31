# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pinned delegation on a declared Claude API backend, from the bus (OMN-27099).

The backend (model, endpoint, output limit) is the delegation routing setting's
``claude_api`` row; the keys are the accounts of the ``claude_api_credits`` setting, in
order, so an account whose limit is reached hands the call to the next one. The call goes
through ``HandlerLlmDelegationCall``, whose guard counts it before it is sent. The answer
is judged by the same gate as every pinned call and leaves the same cost record.
"""

from __future__ import annotations

import asyncio
import logging
import time
from uuid import uuid4

from omnimarket.enums.enum_cost_basis import EnumCostBasis
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_harness_rung_refusal import EnumHarnessRungRefusal
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.routing import routing_tiers_path as rtp
from omnimarket.handlers.routing.claude_api_credits import (
    CreditsReader,
    load_claude_api_credits,
)
from omnimarket.models.delegation.model_claude_api_overlay import ModelClaudeApiBackend
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumDelegationBackendSurface,
    ModelDelegationBackendConfig,
)
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
    ModelHarnessRungRefusal,
)
from omnimarket.models.model_house_tenant import is_house_tenant
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    ModelClaudeApiCreditsOverlay,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.claude_credit_guard import (
    GUARD_PREFIX,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_credential_slot_attempt import (
    ModelCredentialSlotAttempt,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from omnimarket.protocols.protocol_claude_api_backend_call import (
    ProtocolModelEndpointCall,
)
from omnimarket.protocols.protocol_harness_backend_call import (
    ProtocolHarnessAnswerGate,
    ProtocolHarnessCostSink,
)

logger = logging.getLogger(__name__)

_TIER = "pinned"
#: What the attempt record names as the way the call was made.
_ROUTE = "claude_api"
# The fields of a claude_api row the shared backend model does not carry.
_CALL_ONLY = frozenset(
    {"inference_protocol", "credential_refs", "credential_workspace_ids"}
)


def _nothing_was_charged(result: ModelLlmDelegationCallResult) -> str | None:
    """Why no account answered, when none could: a limit, no counter, no price or no key."""
    if result.success:
        return None
    message = result.error_message or ""
    if GUARD_PREFIX in message:
        return message[message.index(GUARD_PREFIX) :]
    if (
        result.failure_class is EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED
        or result.credential_refusal is not None
    ):
        return "no declared Claude account could serve the call"
    return None


def _answering_account(
    credits: ModelClaudeApiCreditsOverlay, tried: tuple[ModelCredentialSlotAttempt, ...]
) -> str | None:
    """The account of the key slot the call ended on."""
    if not tried:
        return None
    return credits.account_of(tried[-1].key_ref)


class HandlerClaudeApiBackendCall:
    """Refuse, or call once, judge and record."""

    def __init__(
        self,
        *,
        gate: ProtocolHarnessAnswerGate,
        cost_sink: ProtocolHarnessCostSink,
        call: ProtocolModelEndpointCall,
        overlay: ModelDelegationRoutingOverlay | None = None,
        credits: CreditsReader = load_claude_api_credits,
    ) -> None:
        self._gate = gate
        self._cost_sink = cost_sink
        self._call = call
        self._overlay = overlay
        self._credits = credits

    def backend(self, backend_id: str | None) -> ModelClaudeApiBackend | None:
        """The declared Claude API backend with this id, or None."""
        if backend_id is None:
            return None
        overlay = self._overlay or rtp.load_delegation_routing_overlay()
        return (
            overlay.claude_api.backend(backend_id)
            if overlay.claude_api is not None
            else None
        )

    async def handle(
        self, request: ModelHarnessBackendCallRequest
    ) -> ModelHarnessBackendCallResult:
        backend = self.backend(request.pinned_backend_id)
        if backend is None:
            return self._refused(request, "the pinned Claude backend is not declared")
        why: list[EnumHarnessRungRefusal] = []
        if request.tenant_slug is None or not is_house_tenant(request.tenant_slug):
            why.append(EnumHarnessRungRefusal.NOT_HOUSE_TENANT)
        if request.surface is not EnumDelegationBackendSurface.INTERNAL:
            why.append(EnumHarnessRungRefusal.NOT_INTERNAL_SURFACE)
        if why:
            rung = ModelHarnessRungRefusal(
                tier=_TIER, backend_id=backend.backend_id, refusals=tuple(why)
            )
            return self._refused(
                request, "the pinned backend refused the request", (rung,)
            )
        try:
            credits = await asyncio.to_thread(self._credits)
        except Exception as exc:  # no limit read, no call
            return self._refused(
                request, f"claude_api_credits is not readable: {type(exc).__name__}"
            )
        if credits.withheld(request.prompt):
            return self._refused(
                request, "the prompt holds a word that never goes to a Claude backend"
            )
        if (
            request.task_class not in backend.capabilities
            and credits.routes.get(request.task_class) != backend.backend_id
        ):
            return self._refused(
                request,
                f"{backend.backend_id} does not declare task class {request.task_class}",
            )
        started = time.monotonic()
        result = await asyncio.to_thread(
            self._call.call_endpoint,
            self._call_request(request, backend, credits),
            backend.endpoint_url,
        )
        unsent = _nothing_was_charged(result)
        if unsent is not None:
            return self._refused(request, unsent)
        return self._judged(
            request,
            backend,
            result,
            time.monotonic() - started,
            _answering_account(credits, result.credential_slots_tried),
        )

    @staticmethod
    def _call_request(
        request: ModelHarnessBackendCallRequest,
        backend: ModelClaudeApiBackend,
        credits: ModelClaudeApiCreditsOverlay,
    ) -> ModelLlmDelegationCallRequest:
        keys = credits.ordered_keys()
        correlation_id = str(request.request_id)
        return ModelLlmDelegationCallRequest(
            request_id=str(uuid4()),
            correlation_id=correlation_id,
            causation_id=correlation_id,
            model_id=backend.model_name,
            provider=backend.backend_id,
            model_tier=backend.tier,
            endpoint_ref=backend.endpoint_url,
            prompt=request.prompt,
            prompt_hash="",
            task_type=request.task_class,
            max_tokens=backend.max_tokens,
            timeout_seconds=min(request.timeout_seconds, backend.timeout_ms / 1000),
            inference_protocol="anthropic_messages",
            credential_refs=tuple(k.key_ref for k in keys),
            credential_workspace_ids={
                k.key_ref: k.workspace_id for k in keys if k.workspace_id is not None
            },
        )

    def _judged(
        self,
        request: ModelHarnessBackendCallRequest,
        backend: ModelClaudeApiBackend,
        result: ModelLlmDelegationCallResult,
        wall_seconds: float,
        account: str | None,
    ) -> ModelHarnessBackendCallResult:
        row = {k: v for k, v in backend.row().items() if k not in _CALL_ONLY}
        verdict = (
            self._gate.judge(
                request,
                ModelDelegationBackendConfig.model_validate(row),
                result.content or "",
            )
            if result.success
            else None
        )
        accepted = verdict is not None and verdict.accepted
        # The guard priced the answer from the setting that admitted it, or not at all.
        cost = (
            None
            if result.cost_basis is EnumCostBasis.UNKNOWN
            else result.actual_cost_usd
        )
        failure = result.failure_class.value if result.failure_class else "unknown"
        record = ModelHarnessAttemptRecord(
            request_id=request.request_id,
            attempt=1,
            tier=_TIER,
            backend_id=backend.backend_id,
            harness=_ROUTE,
            model_name=result.served_model_id if result.success else backend.model_name,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            cost_usd=cost,
            wall_seconds=wall_seconds,
            exit_cause="completed" if result.success else failure,
            accepted=accepted,
            gate_kind=verdict.gate_kind if verdict is not None else None,
            gate_reasons=verdict.reasons if verdict is not None else (),
            caller_lane=request.caller_lane,
            account=account,
        )
        try:
            self._cost_sink.record(record)
        except Exception as exc:  # a cost record must never fail the call
            logger.warning(
                "claude api cost record for %s not delivered: %s",
                request.request_id,
                type(exc).__name__,
            )
        return ModelHarnessBackendCallResult(
            request_id=request.request_id,
            status="completed" if accepted else "rejected",
            ok=accepted,
            content=(result.content or "") if accepted else "",
            backend_id=backend.backend_id if accepted else None,
            model_name=record.model_name if accepted else None,
            attempts=(record,),
            detail="" if accepted else "the Claude answer was not accepted",
        )

    @staticmethod
    def _refused(
        request: ModelHarnessBackendCallRequest,
        detail: str,
        rungs: tuple[ModelHarnessRungRefusal, ...] = (),
    ) -> ModelHarnessBackendCallResult:
        return ModelHarnessBackendCallResult(
            request_id=request.request_id,
            status="refused",
            ok=False,
            refused_rungs=rungs,
            detail=detail,
        )


__all__ = ["HandlerClaudeApiBackendCall"]
