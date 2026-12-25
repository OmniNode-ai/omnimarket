# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Recover the result of a gateway call that answered ``delivery_uncertain``.

The gateway signs its receipt and never looks the call up again, so the caller
does. This handler keeps the signed receipt byte for byte, reads the dispatch
status by invocation id, and records a matching answer as a separate
observation. It holds no tool arguments and no send path.

The status read is the node's only outbound call: a bounded GET over the HTTP
transport the contract declares. No redirects are followed and no proxy setting
is read from the environment.
"""

from __future__ import annotations

import base64
import json
import logging
from urllib.parse import quote

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import JsonValue

from omnimarket.nodes.node_mcp_uncertain_delivery_recovery_effect.handlers.recovery_store import (
    RecoveryStore,
)
from omnimarket.nodes.node_mcp_uncertain_delivery_recovery_effect.models.model_uncertain_delivery_recovery import (
    INVOCATION_PLACEHOLDER,
    EnumRecoveryReason,
    EnumRecoveryState,
    ModelRecoveryObservation,
    ModelUncertainDeliveryRecoveryRequest,
    ModelUncertainDeliveryRecoveryResult,
)

logger = logging.getLogger(__name__)

STATE_SUBDIRECTORY = "mcp-uncertain-delivery"


async def read_dispatch_status(
    url: str, *, timeout_seconds: float, max_response_bytes: int
) -> tuple[int, bytes]:
    """Return the status code and raw body of ``url``, refusing an oversized one."""
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    async with (
        httpx.AsyncClient(
            follow_redirects=False, timeout=timeout_seconds, trust_env=False
        ) as client,
        client.stream("GET", url, headers=headers) as response,
    ):
        if response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError("status response is encoded")
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > max_response_bytes:
                raise ValueError("status response is over the byte cap")
        return response.status_code, bytes(body)


def signed_fields(receipt: str, public_key_b64: str) -> dict[str, object] | None:
    """The receipt's signed fields, or None when the signature does not verify."""
    try:
        bundle = json.loads(receipt)
        signing_input = bundle["signing_input"].encode("utf-8")
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64))
        key.verify(base64.b64decode(bundle["signature"]), signing_input)
        fields = json.loads(signing_input)
    except (AttributeError, InvalidSignature, KeyError, TypeError, ValueError):
        return None
    return fields if isinstance(fields, dict) else None


def echo_mismatch(
    payload: dict[str, JsonValue],
    *,
    invocation_id: str,
    tool_name: str,
    idempotency_key: str,
) -> EnumRecoveryReason | None:
    """Name the first identity echo that is missing or differs from the request."""
    if payload.get("invocation_id") != invocation_id:
        return EnumRecoveryReason.INVOCATION_ECHO_MISMATCH
    if payload.get("tool") != tool_name:
        return EnumRecoveryReason.TOOL_ECHO_MISMATCH
    if payload.get("idempotency_key") != idempotency_key:
        return EnumRecoveryReason.IDEMPOTENCY_KEY_ECHO_MISMATCH
    return None


class HandlerMcpUncertainDeliveryRecovery:
    """Holds nothing in memory: the caller's state directory is all it knows."""

    async def handle(
        self, request: ModelUncertainDeliveryRecoveryRequest
    ) -> ModelUncertainDeliveryRecoveryResult:
        store = RecoveryStore(request.state_dir / STATE_SUBDIRECTORY)
        # The receipt is kept first, whatever happens next: it is the evidence.
        digest = store.save_receipt(request.signed_receipt.encode("utf-8"))

        def unresolved(
            reason: EnumRecoveryReason,
            invocation_id: str | None = None,
            status_reads: int = 0,
        ) -> ModelUncertainDeliveryRecoveryResult:
            logger.info("uncertain delivery unresolved: %s", reason.value)
            return ModelUncertainDeliveryRecoveryResult(
                correlation_id=request.correlation_id,
                state=EnumRecoveryState.UNRESOLVED,
                reason=reason,
                receipt_sha256=digest,
                invocation_id=invocation_id,
                status_reads=status_reads,
            )

        fields = signed_fields(request.signed_receipt, request.receipt_public_key_b64)
        if fields is None:
            return unresolved(EnumRecoveryReason.RECEIPT_INVALID)
        invocation_id = fields.get("idempotency_record_id")
        if not isinstance(invocation_id, str) or not invocation_id:
            return unresolved(EnumRecoveryReason.RECEIPT_INVALID)
        if fields.get("outcome") != "delivery_uncertain":
            return unresolved(EnumRecoveryReason.RECEIPT_NOT_UNCERTAIN, invocation_id)
        if fields.get("tool") != request.tool_name:
            return unresolved(EnumRecoveryReason.RECEIPT_TOOL_MISMATCH, invocation_id)

        def resolved(
            observation: ModelRecoveryObservation,
            *,
            newly_resolved: bool,
            status_reads: int,
        ) -> ModelUncertainDeliveryRecoveryResult:
            if (
                observation.tool_name != request.tool_name
                or observation.idempotency_key != request.idempotency_key
            ):
                return unresolved(
                    EnumRecoveryReason.REQUEST_IDENTITY_MISMATCH,
                    invocation_id,
                    status_reads,
                )
            return ModelUncertainDeliveryRecoveryResult(
                correlation_id=request.correlation_id,
                state=EnumRecoveryState.RESOLVED,
                reason=EnumRecoveryReason.COMPLETED,
                receipt_sha256=observation.receipt_sha256,
                invocation_id=invocation_id,
                newly_resolved=newly_resolved,
                status_reads=status_reads,
                result=observation.result,
            )

        stored = store.load_observation(invocation_id)
        if stored is not None:
            return resolved(stored, newly_resolved=False, status_reads=0)

        url = request.status_url_template.replace(
            INVOCATION_PLACEHOLDER, quote(invocation_id, safe="")
        )
        try:
            status_code, body = await read_dispatch_status(
                url,
                timeout_seconds=request.status_timeout_seconds,
                max_response_bytes=request.max_status_response_bytes,
            )
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return unresolved(EnumRecoveryReason.STATUS_UNREACHABLE, invocation_id, 1)
        if status_code == 404:
            return unresolved(EnumRecoveryReason.STATUS_HTTP_404, invocation_id, 1)
        if status_code != 200:
            return unresolved(EnumRecoveryReason.STATUS_HTTP_ERROR, invocation_id, 1)
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            return unresolved(
                EnumRecoveryReason.STATUS_INVALID_RESPONSE, invocation_id, 1
            )
        if payload.get("status") != "completed":
            return unresolved(EnumRecoveryReason.STATUS_NOT_COMPLETED, invocation_id, 1)
        mismatch = echo_mismatch(
            payload,
            invocation_id=invocation_id,
            tool_name=request.tool_name,
            idempotency_key=request.idempotency_key,
        )
        if mismatch is not None:
            return unresolved(mismatch, invocation_id, 1)
        result = payload.get("result")
        if not isinstance(result, dict):
            return unresolved(
                EnumRecoveryReason.STATUS_INVALID_RESPONSE, invocation_id, 1
            )

        observation = ModelRecoveryObservation(
            receipt_sha256=digest,
            invocation_id=invocation_id,
            tool_name=request.tool_name,
            idempotency_key=request.idempotency_key,
            result=result,
        )
        if store.record_observation(observation):
            return resolved(observation, newly_resolved=True, status_reads=1)
        first = store.load_observation(invocation_id)
        if first is None:
            raise RuntimeError("observation exists but cannot be read")
        return resolved(first, newly_resolved=False, status_reads=1)
