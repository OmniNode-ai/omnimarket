# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pinned local delegation effect per trial call. No ladder or workspace tools."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from ipaddress import ip_address
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.events.provider_payload_digest import provider_payload_sha256
from omnimarket.handlers.routing.delegation_backend_resolution import (
    resolve_delegation_backend,
)
from omnimarket.nodes.node_llm_delegation_call_effect import HandlerLlmDelegationCall


@dataclass(frozen=True)
class TrialReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    request_id: str | None = None
    output_hash: str | None = None


class TrialProviderError(RuntimeError):
    """Expose only a bounded outcome label. Keep partial replies in private evidence."""

    def __init__(
        self,
        reason: Literal[
            "provider_error", "output_limit", "empty_reply", "unconfirmed_reply"
        ],
        reply: TrialReply | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.reply = reply


@dataclass(frozen=True)
class PinnedProvider:
    """A replay needs only the recorded identity and generation parameters.

    Live calls require the endpoint digest checked during preflight. The
    revision identifies the externally inspected installation. Delegation
    itself confirms only the model ID through the endpoint's inventory.
    """

    model: str
    backend_id: str
    model_revision: str
    max_tokens: int
    temperature: float
    endpoint_sha256: str | None = None

    def __post_init__(self) -> None:
        if not all(
            value.strip()
            for value in (self.model, self.backend_id, self.model_revision)
        ):
            raise ValueError("trial requires a model, backend and revision")
        if (
            self.max_tokens < 1
            or not math.isfinite(self.temperature)
            or self.temperature < 0
        ):
            raise ValueError("invalid trial generation parameters")

    def payload(self, prompt: str, schema: dict[str, object]) -> dict[str, object]:
        """Build exactly the same model input for a fixture and a live call."""
        return {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "code_edit",
                    "strict": True,
                    "schema": deepcopy(schema),
                },
            },
        }

    def invoke(
        self, payload: dict[str, object], *, call_id: UUID, run_id: UUID
    ) -> TrialReply:
        if not self.endpoint_sha256:
            raise RuntimeError("live trial requires a preflight endpoint digest")
        messages = payload.get("messages")
        directive = payload.get("response_format")
        if (
            not isinstance(messages, list)
            or len(messages) != 1
            or not isinstance(messages[0], dict)
            or not isinstance(prompt := messages[0].get("content"), str)
            or not isinstance(directive, dict)
            or not isinstance(spec := directive.get("json_schema"), dict)
            or not isinstance(schema := spec.get("schema"), dict)
            or payload != self.payload(prompt, schema)
        ):
            raise RuntimeError("invalid single-edit trial payload")

        backend = resolve_delegation_backend(
            "code_generation", backend_id=self.backend_id
        )
        endpoint = urlsplit(backend.endpoint_ref)
        if (
            backend.backend_id != self.backend_id
            or backend.model_id != self.model
            or sha256(backend.endpoint_ref.encode()).hexdigest() != self.endpoint_sha256
            or endpoint.scheme not in ("http", "https")
            or not endpoint.hostname
            or not ip_address(endpoint.hostname).is_private
            or backend.tier != "local"
            or backend.inference_protocol != "openai_chat"
            or not backend.supports_response_format_json_schema
            or backend.secret_ref
            or backend.api_key_env
            or backend.credential_refs
            or backend.extra_headers
            or self.max_tokens > backend.max_tokens
        ):
            raise RuntimeError("trial local backend differs from preflight")
        request = ModelLlmDelegationCallRequest(
            request_id=str(call_id),
            correlation_id=str(run_id),
            causation_id=str(run_id),
            model_id=backend.model_id,
            model_id_source=backend.model_id_source,
            provider=backend.backend_id,
            model_tier=backend.tier,
            endpoint_ref=backend.endpoint_ref,
            prompt=prompt,
            prompt_hash=sha256(prompt.encode()).hexdigest(),
            expected_payload_sha256=provider_payload_sha256(payload),
            task_type="code_generation",
            timeout_seconds=backend.timeout_ms / 1000,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            provider_request_options={
                "chat_template_kwargs": {"enable_thinking": False}
            },
            response_format=directive,
            inline_reasoning_terminator=backend.inline_reasoning_terminator,
        )
        try:
            result = HandlerLlmDelegationCall()(request)
        except (ValueError, TypeError, OSError, RuntimeError):
            raise TrialProviderError("provider_error") from None
        if not result.success:
            raise TrialProviderError("provider_error")
        text = result.content or ""
        if (
            result.request_id != request.request_id
            or result.served_model_id != self.model
            or result.earlier_model_attempts
            or result.credential_slots_tried
            or result.file_tool_calls
            or result.http_status != 200
            or result.output_hash != sha256(text.encode()).hexdigest()
            or result.tokens_in < 0
            or not 0 <= result.tokens_out <= self.max_tokens
        ):
            raise TrialProviderError("unconfirmed_reply")
        measured = result.usage_source == EnumUsageSource.MEASURED
        charge = result.provider_reported_cost_usd
        reply = TrialReply(
            text,
            result.tokens_in if measured else None,
            result.tokens_out if measured else None,
            float(charge) if charge is not None else None,
            result.request_id,
            result.output_hash,
        )
        if result.finish_reason == EnumProviderFinishReason.LENGTH:
            raise TrialProviderError("output_limit", reply)
        if not text.strip():
            raise TrialProviderError("empty_reply", reply)
        if result.finish_reason != EnumProviderFinishReason.STOP:
            raise TrialProviderError("unconfirmed_reply", reply)
        return reply
