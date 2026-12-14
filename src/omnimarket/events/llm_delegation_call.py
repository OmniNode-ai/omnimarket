# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared LLM-delegation-call event model — canonical home for a cross-node contract.

``ModelLlmDelegationCallRequest`` is owned by ``node_llm_delegation_call_effect``
(the effect that actually places the call) but is also consumed by
``node_swarm_subtask_state_reducer`` (folding the resulting completion event into
per-subtask FSM state). It must not live inside either node's own package to
avoid the cross-node reach-in ``tests/test_no_cross_node_reach_in.py`` guards
against (OMN-14534 / OMN-9263 precedent).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.delegation.prompt_text_block import (
    ModelPromptMessage,
    ModelPromptTextBlock,
)
from omnimarket.models.review_cost.model_review_call_provenance import (
    ModelReviewCallProvenance,
)

#: Anthropic allows at most four cache breakpoints in one request.
MAX_CACHE_BREAKPOINTS = 4
#: Headers a caller may never put in ``provider_headers``: the credential is
#: attached at the effect boundary and nowhere else.
_CREDENTIAL_HEADERS = frozenset(
    {"authorization", "x-api-key", "api-key", "proxy-authorization", "cookie"}
)


def provider_payload_sha256(payload: Mapping[str, object]) -> str:
    """Hash all provider-bound JSON, preserving nulls and order within lists."""
    raw = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


class ModelLlmDelegationCallRequest(BaseModel):
    """Input to HandlerLlmDelegationCall — one LLM API call to execute.

    endpoint_ref carries the routing-supplied endpoint URL. The handler never
    resolves endpoint authority from os.environ at call time.
    prompt is in-memory only and must never be persisted or emitted to Kafka.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    request_id: str
    correlation_id: str
    causation_id: str

    model_id: str
    """Identifier of the model to call (e.g. 'Qwen/Qwen3-Coder-480B-A35B-Instruct')."""

    model_id_source: str = ""
    """OMN-18670: one line naming WHICH artifact supplied ``model_id``.

    Resolved by the routing authority (``resolve_delegation_backend``) and
    carried verbatim into the fail-closed ``model_attribution_mismatch``
    refusal, so a stale machine-local overlay is diagnosable from the refusal
    alone. Before this field the refusal named the configured literal and the
    endpoint but not the file, and the file that actually supplied it lives in
    ``$HOME`` where no repository grep can reach it.

    Empty when the caller resolved the backend outside the routing authority.
    The guard refuses either way — provenance enriches the message and is never
    a precondition of the refusal.
    """

    endpoint_ref: str
    """Routing-supplied endpoint URL for this call."""

    prompt: str = ""
    """Raw prompt. In-memory only — never persisted or published to Kafka.

    Empty only when ``system_blocks`` or ``messages`` carry the prompt (OMN-20910).
    """

    prompt_hash: str
    """SHA-256 of prompt. Stored in events for correlation and deduplication."""

    expected_payload_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    """Opt in to a pinned single request. Before sending, require a confirmed
    served model and an exact digest of the assembled provider JSON, including
    messages, tools, sampling options and response format.
    """

    system_prompt: str = ""
    """Optional system message prepended to the chat-completions message set.

    Resolved by the routing/task-type layer before the effect runs. Empty means
    no system message is sent (single user message). In-memory only — never
    persisted or published to Kafka.
    """

    inline_reasoning_terminator: str | None = None
    """Backend-declared end of leading inline reasoning; None strips nothing."""

    task_type: str = "generic"
    task_id: str | None = None

    max_tokens: int = 4096
    temperature: float = 0.3

    timeout_seconds: float = Field(gt=0)
    """Per-call HTTP timeout in seconds, resolved from the backend ``timeout_ms``.

    Threaded by the routing/orchestrator layer from the contract-resolved
    per-backend ``timeout_ms`` (÷1000) so the transport honors the configured
    backend timeout instead of a hardcoded cap (OMN-13170). Required — there is
    no silent default that would override contract config.
    """

    # Cost provenance carried from the routing layer
    routing_policy_hash: str = ""
    registry_hash: str = ""
    pricing_manifest_version: str = ""
    pricing_manifest_hash: str = ""

    # Per-call attempt metadata
    attempt_number: int = 1
    model_tier: str = "unknown"
    provider: str = "unknown"

    # Outbound request shaping resolved by the routing/contract layer before the
    # effect runs. extra_headers are static provider headers from the bifrost
    # backend config; provider_request_options are inference-protocol options
    # (e.g. chat_template_kwargs) merged into the chat-completions payload. Both
    # default empty so existing callers are unaffected.
    extra_headers: dict[str, str] = Field(default_factory=dict)
    provider_request_options: dict[str, Any] = Field(default_factory=dict)

    # OMN-19998: when set, the model is offered read-only list_dir and read_file
    # tools rooted at this folder on the OpenAI-compatible protocol.
    file_tools_root: str | None = None

    response_format: dict[str, Any] | None = Field(default=None)
    """OMN-15482: caller-declared response-format directive (e.g.
    ``{"type": "json_object"}``), forwarded verbatim as a wire parameter on the
    outbound chat-completions payload.

    Distinct from ``provider_request_options``, which carries backend-specific
    inference-protocol shaping resolved by the routing layer: this field carries
    the CONSUMER's own requirement, threaded from
    ``ModelDelegateSkillRequest.response_format``. Keeping them separate is what
    lets the routing layer reserve the ``response_format`` key against profile
    overrides instead of two producers racing for it.

    ``None`` (the default) omits the key from the payload entirely, byte-
    preserving the pre-existing outbound request for every caller that does not
    set one."""

    secret_ref: str | None = Field(default=None)
    """Logical secret reference (e.g. ``llm.glm.api_key``) for the backend's API key.

    Carried verbatim from the routing authority's ``ModelResolvedDelegationBackend.
    secret_ref``. The effect handler resolves it to the literal key value through the
    canonical ``ProtocolSecretStore`` at the call boundary and attaches it as an
    ``Authorization: Bearer <key>`` header (OMN-13861) — mirroring the sibling
    ``HandlerInferenceIntent`` path. Only the reference NAME is carried here; the
    secret VALUE is never resolved in the routing/composition layer, never persisted,
    and never emitted to Kafka. ``None`` means an unauthenticated backend (local tier)."""

    api_key_env: str | None = Field(default=None)
    """OMN-13943: the backend's own contract-declared literal env-var NAME
    (e.g. ``GEMINI_API_KEY``, ``OPEN_ROUTER_API_KEY``), carried verbatim from
    ``ModelResolvedDelegationBackend.api_key_env``. Resolved as an ADDITIONAL
    fallback at the effect boundary when ``secret_ref``'s dotted convention
    mapping misses — distinct from ``secret_ref``, never a substitute for it.
    ``None`` when the backend config declares no ``api_key_env``."""

    review: ModelReviewCallProvenance | None = Field(default=None)
    """OMN-20910: the Hostile Review run this call is made for, copied by the
    review gateway from the review's request metadata. When set, the effect
    records the cost of every provider attempt of this call under it. ``None``
    (the default) records nothing, so no other caller is affected."""

    # OMN-20910: the native Anthropic Messages protocol. ``openai_chat`` (the
    # default) is the OpenAI-compatible path every caller used before; a call
    # that names no protocol is byte-for-byte unchanged.
    inference_protocol: Literal["openai_chat", "anthropic_messages"] = "openai_chat"
    # Wire protocol of ``endpoint_ref``; ``anthropic_messages`` posts to ``/v1/messages``.

    # OMN-27099: ordered store key names for one backend (slot 1 first). Names only,
    # never values. When set, the effect tries them in order inside this one request
    # (credit, billing or auth refusal: next key; a 429: the same key once, then the
    # next) and names each slot tried on the result. ``secret_ref`` is then ignored;
    # an empty tuple keeps the single-credential path unchanged.
    credential_refs: tuple[str, ...] = ()

    # OMN-27099: the workspace id of each ordered key, keyed by the key's store NAME.
    # A slot whose name is listed sends ``anthropic-workspace-id`` on every call it
    # makes. Workspace ids are not secrets; no key value is ever carried here.
    credential_workspace_ids: dict[str, str] = Field(default_factory=dict)

    system_blocks: tuple[ModelPromptTextBlock, ...] = ()
    """Ordered system text blocks, each with an optional cache breakpoint and TTL."""

    messages: tuple[ModelPromptMessage, ...] = ()
    """Ordered conversation turns of text blocks, each with an optional breakpoint."""

    tool_schema: dict[str, Any] | None = Field(default=None)
    """One tool (``name``, ``description``, ``input_schema``) the reply is returned through."""

    tool_choice: dict[str, Any] | None = Field(default=None)
    """Native ``tool_choice``; ``{"type": "tool", "name": ...}`` forces the schema."""

    # Non-secret provider headers only (``anthropic-workspace-id``); never a credential.
    provider_headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _one_representation_per_protocol(self) -> Self:
        native_fields = [
            name
            for name, present in (
                ("system_blocks", bool(self.system_blocks)),
                ("messages", bool(self.messages)),
                ("tool_schema", self.tool_schema is not None),
                ("tool_choice", self.tool_choice is not None),
            )
            if present
        ]
        if native_fields and self.inference_protocol != "anthropic_messages":
            raise ValueError(
                f"{', '.join(native_fields)} need inference_protocol "
                "'anthropic_messages'"
            )
        if self.inference_protocol == "anthropic_messages":
            if self.system_blocks or self.messages:
                if self.prompt or self.system_prompt:
                    raise ValueError(
                        "system_blocks/messages replace prompt and system_prompt; "
                        "a call has one representation"
                    )
                if not self.messages:
                    raise ValueError("system_blocks need at least one message")
            if self.response_format is not None:
                raise ValueError(
                    "response_format is the OpenAI-compatible directive; the native "
                    "protocol returns a schema through tool_schema and tool_choice"
                )
            if self.tool_choice is not None and self.tool_schema is None:
                raise ValueError("tool_choice needs tool_schema")
        breakpoints = sum(
            block.cache_ttl is not None
            for block in (
                *self.system_blocks,
                *(b for message in self.messages for b in message.blocks),
            )
        )
        if breakpoints > MAX_CACHE_BREAKPOINTS:
            raise ValueError(
                f"{breakpoints} cache breakpoints; the provider allows at most "
                f"{MAX_CACHE_BREAKPOINTS}"
            )
        credential = _CREDENTIAL_HEADERS.intersection(
            name.lower() for name in self.provider_headers
        )
        if credential:
            raise ValueError(
                f"provider_headers carries non-secret headers only; got {', '.join(sorted(credential))}"
            )
        return self
