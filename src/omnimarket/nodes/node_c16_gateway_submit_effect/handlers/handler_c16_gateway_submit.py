# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Sends one C16 probe submission to a gateway, and once more when it could not be authenticated.

A 503 ``authentication is temporarily unavailable`` is answered before a run is admitted, so the
second send takes a new correlation id and is the one graded; the refused send is returned beside
it. A submit that got no answer at all keeps its own resend under the same correlation id, which
the gateway recovers to the run it already admitted. Any other answer is returned as given.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Final

from omnibase_infra.handlers.c16_gateway_http import (
    HttpAnswer,
    http_request,
    send_once_more_if_unanswered,
)

from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.nodes.node_c16_gateway_submit_effect.models.model_c16_gateway_submit import (
    ModelC16GatewaySubmission,
    ModelC16GatewaySubmitRequest,
    ModelC16GatewaySubmitResult,
)

AUTH_UNAVAILABLE_DETAIL: Final = "authentication is temporarily unavailable"


class HandlerC16GatewaySubmit:
    """Submit one delegation workflow and say what the gateway answered."""

    def __init__(
        self,
        *,
        http: Callable[..., HttpAnswer] = http_request,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = http
        self._sleep = sleep

    def handle(
        self, request: ModelC16GatewaySubmitRequest
    ) -> ModelC16GatewaySubmitResult:
        # Raises, naming the reference only, before anything is sent.
        secret = resolve_api_key_loop_safe(request.api_key_ref, required=True)
        key = secret.get_secret_value().strip() if secret else ""
        if not key:
            raise ValueError(f"{request.api_key_ref} is blank; nothing was sent")
        first, unauthenticated = self._send(request, key)
        if not unauthenticated or request.refusal_pause_s is None:
            return ModelC16GatewaySubmitResult(**first.model_dump())
        self._sleep(request.refusal_pause_s)
        second, _ = self._send(request, key)
        return ModelC16GatewaySubmitResult(**second.model_dump(), refused=(first,))

    def _send(
        self, request: ModelC16GatewaySubmitRequest, key: str
    ) -> tuple[ModelC16GatewaySubmission, bool]:
        """One submission, and whether it could not be authenticated."""
        correlation_id = str(uuid.uuid4())
        body = {
            "workflow_type": request.workflow_type,
            "payload": dict(request.payload),
            "correlation_id": correlation_id,
        }
        (status, answer, error), resent = send_once_more_if_unanswered(
            lambda: self._http(
                "POST",
                request.url,
                api_key=key,
                body=body,
                timeout=request.timeout_s,
            )
        )
        answered = answer if isinstance(answer, dict) else {}
        workflow_id = answered.get("workflow_id")
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            workflow_id = None
        if status != 202 and error is None:
            # The gateway's own refusal (never the request), so a red names its cause.
            error = f"submit answered {status}: {str(answer)[:200] or 'no body'}"
        submission = ModelC16GatewaySubmission(
            submit_status=status,
            workflow_id=workflow_id,
            correlation_id=correlation_id,
            error=error,
            resent=resent,
        )
        unauthenticated = (
            status == 503 and answered.get("detail") == AUTH_UNAVAILABLE_DETAIL
        )
        return submission, unauthenticated
