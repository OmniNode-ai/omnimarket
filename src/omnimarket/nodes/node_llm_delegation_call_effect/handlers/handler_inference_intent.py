# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerInferenceIntent — executes ModelInferenceIntent from the delegation orchestrator.

Subscribes to onex.cmd.omnibase-infra.delegation-inference-request.v1.
Receives ModelInferenceIntent (base_url carries the COMPLETE endpoint URL
resolved by the orchestrator routing decision and is posted VERBATIM — OMN-12815),
executes the LLM HTTP call, and publishes ModelInferenceResponseData to
onex.evt.omnibase-infra.inference-response.v1 so the orchestrator's
DispatcherInferenceResponse can consume it.

This handler is the Kafka-native inference-intent consumer for the delegation
chain — the orchestrator publishes the intent, this node consumes it (OMN-12294).

OMN-13215: every delegation tier — including the ceiling — executes through this
single canonical HTTP inference path. The ceiling tier is swappable across
providers (gemini / glm / openrouter / claude) purely via the routing
contract/overlay (per-tier provider + endpoint + model + ``api_key_ref``); no
shelled-CLI tier remains. The former ``cli://`` subprocess backend was removed.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any, Final, Literal
from uuid import uuid4

import httpx
from omnibase_core.container import ModelONEXContainer
from omnibase_core.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass as CoreDelegationFailureClass,
)
from omnibase_core.models.delegation.wire import (
    EnumCredentialSource,
    ModelDelegationContractEvidence,
    ModelDelegationRawResponse,
    ModelInferenceIntent,
    ModelInferenceResponseData,
)

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_provider_finish_reason import (
    BROKEN_OFF_MESSAGE,
    REFUSED_BY_PROVIDER_MESSAGE,
    EnumProviderFinishReason,
)
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.delegation_call_budget_reader import (
    require_call_budget_s,
    require_call_ceiling_s,
)
from omnimarket.handlers.delegation_thinking_control import (
    REASONING_ONLY_TRUNCATION_ERROR_MESSAGE,
)
from omnimarket.handlers.delegation_tool_format_control import (
    is_unexpected_tool_format_answer,
    with_no_tools_note,
)
from omnimarket.handlers.provider_secret_scrubbing import scrub_key_values
from omnimarket.handlers.routing.byok_model_discovery import (
    describe_discovery_refusal,
    discover_byok_model_sync,
    model_not_chosen_message,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    BYOK_MODEL_UNRESOLVED,
    ModelByokProviderBackend,
    resolve_byok_backend_by_endpoint,
    token_limit_field_for_endpoint,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    describe_model_name_source,
)
from omnimarket.handlers.routing.provider_client_headers import client_headers
from omnimarket.inference.local_byok_credential_adapter import (
    MODEL_CHOSEN_BY_CATALOGUE,
    resolve_local_byok_model_chooser,
)
from omnimarket.inference.protocol_config import apply_inference_protocol
from omnimarket.inference.provider_finish_reason import (
    TRUNCATED_RESPONSE_ERROR_MESSAGE,
    finish_reason_from_choice,
    is_truncated_by_output_budget,
)
from omnimarket.inference.provider_response_error import (
    IN_BODY_ERROR_MESSAGE_PREFIX,
    ModelProviderResponseError,
    describe_provider_refusal,
    failure_class_for_status,
    mark_do_not_retry,
    provider_error_from_body,
    provider_message_from_text,
    provider_said_do_not_retry,
    scrub_secrets,
    secrets_from_headers,
)
from omnimarket.inference.secret_store_resolver import (
    SecretResolutionError,
    resolve_api_key,
)
from omnimarket.models.delegation.model_provider_refusal_text_tail import (
    PROVIDER_REFUSAL_TEXT_TAIL,
)
from omnimarket.models.delegation.model_provider_request_fields import (
    ModelProviderRequestFieldsRequest,
)
from omnimarket.models.model_call_correlation import (
    SELF_HOSTED_CORRELATION_HEADER,
    SELF_HOSTED_CORRELATION_QUERY_PARAM,
)
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.nodes.contract_topics import (
    contract_publish_topics,
    contract_topic_of_payload,
)
from omnimarket.nodes.node_inference_credentials.container.container_customer_server_call import (
    CUSTOMER_SERVER_CALL,
)
from omnimarket.nodes.node_llm_delegation_call_effect.customer_reserved_slots import (
    is_self_hosted_endpoint as _is_self_hosted_endpoint,
)
from omnimarket.nodes.node_llm_delegation_call_effect.customer_reserved_slots import (
    with_reserved_slot,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    anthropic_messages,
    transport,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_inference_call_budget import (
    INFERENCE_TIMEOUT_LOG_TOKEN,
)
from omnimarket.nodes.node_llm_delegation_call_effect.own_machine_call import (
    ask_own_machine,
)
from omnimarket.nodes.node_llm_delegation_call_effect.own_machine_settings import (
    load_own_machine_settings,
)
from omnimarket.nodes.node_llm_delegation_call_effect.provider_usage_cost import (
    provider_reported_cost,
)
from omnimarket.nodes.node_provider_request_fields_compute.container.container_provider_request_fields import (
    PROVIDER_REQUEST_FIELDS,
)
from omnimarket.nodes.node_sent_key_removal_compute.container.container_sent_key_removal import (
    SENT_KEY_REMOVAL,
)
from omnimarket.tenant_credential_ref import is_tenant_credential_ref

logger = logging.getLogger(__name__)

_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"

# Topic is sourced from the node contract at import time — never hardcoded inline.
# The _get_inference_response_topic() call below fails fast if the contract drifts.
_INFERENCE_RESPONSE_TOPIC_SUFFIX = (
    "inference-response.v1"  # onex-topic-allow: suffix used only for contract lookup
)
_RESERVED_PROVIDER_REQUEST_KEYS = frozenset(
    {
        "model",
        "messages",
        "max_tokens",
        "max_completion_tokens",
        "temperature",
        "response_format",
    }
)
_MAX_PROVIDER_ERROR_BODY_CHARS = 1000
# OMN-13215: every delegation tier (including the ceiling) executes through the
# canonical HTTP inference path. Endpoint URLs are COMPLETE verbatim URLs resolved
# per-tier from the routing contract + overlay. Non-HTTP schemes (the deleted
# ``cli://`` shell-out tier) are a config-drift error and fail closed here — there
# is no subprocess fallback.
_SUPPORTED_URL_SCHEMES = ("http://", "https://")

# OMN-20299: a request a self-hosted model server answered either joins a
# ``delegation_events`` run or bypassed the delegation nodes, and the server's
# own log is the one record no caller can skip. The .201 vLLM access log keeps
# each request's path and query string, so the run's correlation id rides in the
# query string, and in a header for any log that records headers. Only a
# private or loopback address gets them; a third-party provider never does.

# OMN-24039: the ceiling is read per call from the code budget overlay.

CREDENTIAL_UNRESOLVED_ONEX_CODE: Final[
    Literal["ONEX_MARKET_EFFECT_CREDENTIAL_UNRESOLVED"]
] = "ONEX_MARKET_EFFECT_CREDENTIAL_UNRESOLVED"

# OMN-18201: the two expectations under which a credential is REQUIRED. NONE is
# a positive declaration that the backend takes none, and an absent expectation
# is a producer that predates the field -- neither is in this set, so neither
# changes behaviour.
_CREDENTIAL_REQUIRED_EXPECTATIONS: frozenset[EnumCredentialSource] = frozenset(
    {EnumCredentialSource.CUSTOMER_KEY, EnumCredentialSource.HOUSE}
)


class _DeadlineByteStream(httpx.SyncByteStream):
    """Enforce the call's absolute deadline while reading response chunks."""

    def __init__(self, stream: httpx.SyncByteStream, *, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._stream:
            if time.monotonic() > self._deadline:
                raise httpx.ReadTimeout("Inference call exceeded its total deadline")
            yield chunk

    def close(self) -> None:
        self._stream.close()


def _deadline_response_hook(*, deadline: float) -> Callable[[httpx.Response], None]:
    def hook(response: httpx.Response) -> None:
        stream = response.stream
        if isinstance(stream, httpx.SyncByteStream):
            response.stream = _DeadlineByteStream(stream, deadline=deadline)

    return hook


class CredentialUnresolvedError(RuntimeError):
    """The route required a credential and this boundary resolved none.

    OMN-18201. Raised BEFORE the outbound request, which is the whole point.
    The header is attached only when a value resolved, and the request is posted
    either way, so a route whose credential never arrived reaches the provider
    unauthenticated and the vendor answers with a 401 that comes back as the
    delegation own failure. Nothing in that sequence is distinguishable from an
    auth-free backend working correctly, which is what makes the loss invisible.

    OMN-18196 ``_credential_source_for`` records that outcome honestly as
    ``NONE``, but it records it after the call has already gone out. This error
    is the refusal that stops the call, and the two compose: the raise leaves
    ``credential_source`` at the ``NONE`` the classifier already assigned, so
    the error response still carries the credential fact without a second
    vocabulary.

    The message names the reference, or names its absence, because that is the
    distinction a receipt cannot reconstruct: whether the route carried a
    reference that resolved to nothing, or carried none at all.

    ``error_code`` is read by ``omnibase_infra`` boundary-failure terminal via
    ``_first_onex_code`` when the exception object reaches the boundary intact,
    and leads the message for the engine-flattened path (the same contract
    ``CustomerKeyRefusedError`` uses, OMN-17930).
    """

    error_code: str

    def __init__(
        self,
        *,
        expected: EnumCredentialSource,
        api_key_ref: str | None,
        tenant_id: str | None,
    ) -> None:
        self.expected = expected
        self.api_key_ref = api_key_ref
        self.tenant_id = tenant_id
        self.error_code = CREDENTIAL_UNRESOLVED_ONEX_CODE
        held = (
            f"reference {api_key_ref!r} resolved to no usable value"
            if api_key_ref
            else "the intent carried no credential reference at all"
        )
        super().__init__(
            f"[{CREDENTIAL_UNRESOLVED_ONEX_CODE}] "
            f"delegation.credential.unresolved: the route declared "
            f"expected_credential_source={expected.value} for tenant "
            f"{tenant_id!r} but {held}. Refusing the provider call: an "
            "outbound request with no Authorization header would spend the "
            "route unauthenticated and report the vendor for a condition the "
            "platform can refuse locally."
        )


class ProviderRefusalError(RuntimeError):
    """A typed provider refusal about the account or the model (OMN-20157).

    Raised for a 402 or billing refusal (``PROVIDER_BILLING``) and a 404
    model-not-found (``PROVIDER_MODEL_NOT_FOUND``). The inference response carries
    the class typed (OMN-20612); the message also leads with the class value and
    quotes the provider with credential shapes scrubbed.
    """

    def __init__(
        self,
        failure_class: EnumDelegationFailureClass,
        message: str,
        *,
        provider_text: str | None = None,
    ) -> None:
        self.failure_class = failure_class
        self.provider_text = provider_text
        marker = failure_class.value.upper()
        super().__init__(
            message if marker.lower() in message.lower() else f"{marker}: {message}"
        )


class ProviderStatusError(RuntimeError):
    """The provider answered an error status, and this is what it means (OMN-28736).

    The class comes from the status. A number or a word in the provider's own text
    never makes an outage a refused key, and a key refused with HTTP 400 is one.
    """

    def __init__(self, failure_class: EnumDelegationFailureClass, message: str) -> None:
        self.failure_class = failure_class
        super().__init__(message)


def _class_of_status(
    status_code: int, refusal: EnumDelegationFailureClass | None
) -> EnumDelegationFailureClass:
    """``refusal`` when the status names one, else an outage, or no known class."""
    if refusal is not None:
        return refusal
    if status_code in (408, 504):
        return EnumDelegationFailureClass.TIMEOUT
    if status_code >= 500:
        return EnumDelegationFailureClass.MODEL_UNAVAILABLE
    return EnumDelegationFailureClass.UNKNOWN


def _class_of_error_in_a_200(
    error: ModelProviderResponseError,
) -> EnumDelegationFailureClass:
    """The class of the same error sent as an HTTP status (OMN-28736)."""
    found = error.failure_class
    if (
        found is EnumDelegationFailureClass.MODEL_UNAVAILABLE
        and error.code is not None
        and 400 <= error.code < 600
    ):
        return _class_of_status(error.code, None)
    return found


def _wire_failure_class(exc: Exception) -> CoreDelegationFailureClass | None:
    """The typed class of a provider's answer, as the inference response carries it.

    OMN-20612. ``None`` for any other failure, and for a class the core enum does
    not declare; the orchestrator then reads the message.
    """
    if (
        not isinstance(
            exc,
            ProviderRefusalError
            | ProviderStatusError
            | ProviderThrottledError
            | InferenceUsageError,
        )
        or exc.failure_class is None
    ):
        return None
    try:
        return CoreDelegationFailureClass(exc.failure_class.value)
    except ValueError:
        return None


class ProviderThrottledError(RuntimeError):
    """The provider answered HTTP 429, keeping its existing error text (OMN-20555)."""

    failure_class = EnumDelegationFailureClass.RATE_LIMITED


class UnexpectedToolFormatError(RuntimeError):
    """The server refused the model's output as an unexpected tool format (OMN-18925).

    The message leads with the class value, which is how the orchestrator, that
    receives only the text, gives it its own failure reason.
    """


class ModelListUnavailableError(RuntimeError):
    """The provider's model list could not be read to resolve a route's model.

    OMN-20157. Worded with "unavailable" so the orchestrator reads the retryable
    ``MODEL_UNAVAILABLE``: it is not evidence about the key or the account.
    """


def _answering_model(
    data: dict[str, Any], requested: str, served_ids: frozenset[str] | None
) -> str:
    """Return the model that answered, or ``""`` when no evidence names it (OMN-18079).

    The requested model is never the fallback: it is what was asked for, not
    what answered. ``served_ids`` is the guard's ``GET /v1/models`` reading; the
    guard refuses the call before this point unless ``requested`` is in it.
    """
    reported = data.get("model")
    if isinstance(reported, str) and reported.strip():
        return reported.strip()
    if served_ids is not None and requested in served_ids:
        return requested
    return ""


class ModelAttributionMismatchError(RuntimeError):
    """The configured model is not one the endpoint serves (OMN-17098).

    Raised BEFORE the chat-completion POST, so no model generated anything. The
    message leads with the ``model_attribution_mismatch`` marker the
    orchestrator's text classifier reads (the same marker ``HandlerLlmDelegationCall``
    emits under OMN-16419), and ``handle`` returns the failure response without a
    ``model_used``: the configured id is exactly the value this guard found to be
    false, so stamping it would restate the false attribution on the response.
    """


def _model_source_attribution(model_id: str, endpoint_url: str) -> str:
    """Return the sentence naming where a mismatching ``model_id`` was configured.

    OMN-18670. The intent carries the resolved model and endpoint but not their
    provenance, so the source is recovered from the routing authority's own merge
    of the tracked contract and any machine-local overlay. When it cannot be
    recovered the sentence says so and names the command that prints it, rather
    than leaving the operator to re-derive the resolution path by hand.
    """
    try:
        source = describe_model_name_source(model_id, endpoint_url)
    except Exception:
        logger.warning(
            "model_attribution_mismatch: could not read the routing contract to "
            "name the source of model_name=%r",
            model_id,
            exc_info=True,
        )
        source = None
    if source:
        return f" The configured value came from: {source}."
    return (
        " No merged routing backend declares this model for this endpoint, so "
        "this refusal cannot name the file that supplied it; run "
        "`python -m omnimarket.cli.cli_explain_routing` to print the merged "
        "routing with a per-key source."
    )


class InferenceUsageError(RuntimeError):
    """Provider returned a usable usage block but no acceptable content.

    OMN-13408: ``finish_reason=length`` (truncation) and an empty message body
    both fail the inference, but the provider STILL returns a real OpenAI-shaped
    ``usage`` block reporting the prompt/completion tokens it metered (and, on a
    reasoning model like ``gemini-2.5-flash``, the thinking tokens that pushed the
    response past ``max_tokens``). Carry that served usage on the exception so the
    error-path ``ModelInferenceResponseData`` reports the real tokens consumed
    instead of defaulting them to 0 — the prior behaviour silently dropped the
    metered usage, so the canonical ``delegation-failed.v1`` terminal recorded
    0/0/0 tokens and $0 cost even though a multi-second metered cloud call ran.

    A transport failure / non-2xx response (raised before any ``response.json()``)
    carries no usage and remains a plain exception with zero-token fallback.

    ``failure_class`` is what an error inside a 200 means, when that is the failure.
    """

    def __init__(
        self,
        message: str,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        failure_class: EnumDelegationFailureClass | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_class = failure_class
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens


def _parse_usage(data: dict[str, Any]) -> tuple[int, int, int]:
    """Parse the OpenAI-compatible ``usage`` block into (prompt, completion, total).

    Tolerant of a missing/blank usage block (zeros). ``total_tokens`` falls back
    to ``prompt + completion`` when the provider omits it; for reasoning models
    the provider-reported total can exceed ``prompt + completion`` (thinking
    tokens) and is preserved as reported.
    """
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or 0) or (
        prompt_tokens + completion_tokens
    )
    return prompt_tokens, completion_tokens, total_tokens


def _reported_charge_fields(data: dict[str, Any]) -> dict[str, Any]:
    """The charge the provider stated for this call, as a response kwarg, if the wire carries one.

    OMN-27474 r6: OpenRouter states each call's charge as ``usage.cost`` (USD). The local call path
    already reads it (``provider_usage_cost.provider_reported_cost``, OMN-23756); this boundary
    dropped it, so a paid cloud run was re-priced from tokens and read as unknown spend. A missing,
    non-numeric or negative figure is no charge (absent), never $0. Guarded on the pinned omnibase_core
    declaring the field, as the tenant round-trip is.
    """
    if "provider_reported_cost_usd" not in ModelInferenceResponseData.model_fields:
        return {}
    charge = provider_reported_cost(data)
    return {} if charge is None else {"provider_reported_cost_usd": charge}


def _finish_reason_fields(
    reason: EnumProviderFinishReason, word: str
) -> dict[str, Any]:
    """Why the provider stopped, as a response kwarg, if the pinned core can carry it.

    OMN-27474 AC39: this boundary reads the provider's ``finish_reason`` (to refuse a
    truncated answer) and then dropped it, so every cloud run's accepted attempt recorded
    ``absent`` and the hosted Workflow page showed no finish reason. ABSENT (the provider
    said nothing) is sent as no value, never as a stated reason. Guarded on the pinned
    omnibase_core declaring the field, as the reported charge is.
    """
    if "finish_reason" not in ModelInferenceResponseData.model_fields:
        return {}
    if reason is EnumProviderFinishReason.ABSENT:
        return {}
    if reason is EnumProviderFinishReason.UNRECOGNISED:
        # OMN-26688 AC11: a word that we do not know is kept as the provider wrote it.
        logger.warning("unknown end word from a provider: %s", word)
        return {"finish_reason": word or reason.value}
    return {"finish_reason": reason.value}


def _tenant_round_trip_fields(intent: ModelInferenceIntent) -> dict[str, Any]:
    """Return the tenant round-trip kwarg for the inference response, if supported.

    OMN-14280 (OMN-14208 slice-2 A-now): the inference effect READS the wire
    tenant the orchestrator stamped onto the intent and ACTS on it — it
    tenant-tags its logs (below) and echoes the tenant back onto
    ``ModelInferenceResponseData`` so the owning tenant is auditable on the
    response and the orchestrator can observability-cross-check it. Guarded on
    the response model exposing ``tenant_id`` (mirrors the producer guard) so
    the effect degrades cleanly against a pre-0.46.8 core during the coordinated
    release window instead of raising ``extra="forbid"`` on every call.
    """
    if "tenant_id" in getattr(ModelInferenceResponseData, "model_fields", {}):
        return {"tenant_id": getattr(intent, "tenant_id", None)}
    return {}


def _attempt_round_trip_fields(intent: ModelInferenceIntent) -> dict[str, Any]:
    """Return the inference-attempt round-trip kwarg for the response (OMN-15542).

    The effect is the only party that can prove which attempt a response came
    from: it holds the intent while the call is outstanding. Echoing the intent's
    ``inference_attempt_id`` back onto ``ModelInferenceResponseData`` is what lets
    the orchestrator reject a delayed response from a route it has already left,
    instead of stamping the previous attempt's model identity onto the current
    endpoint and tier.

    Applied on BOTH the success and the error path — an error response is what
    drives escalation, and a late error from a superseded attempt would otherwise
    escalate the ladder a second time off a route that already moved on.

    Emitted only when the intent actually carries an id and the response model
    exposes the field (mirrors the tenant guard above), so the effect degrades
    to pre-OMN-15542 behavior against an older core instead of raising on
    ``extra="forbid"``.
    """
    attempt_id = getattr(intent, "inference_attempt_id", None)
    if attempt_id is None:
        return {}
    if "inference_attempt_id" in getattr(
        ModelInferenceResponseData, "model_fields", {}
    ):
        return {"inference_attempt_id": attempt_id}
    return {}


def _get_inference_response_topic() -> str:
    """Return the full inference-response publish topic from the contract.

    Fails fast at import time if the contract no longer declares the topic,
    preventing silent mis-wiring.
    """
    declared = contract_publish_topics(_CONTRACT_PATH)
    for topic in declared:
        if topic.endswith(_INFERENCE_RESPONSE_TOPIC_SUFFIX):
            return topic
    raise RuntimeError(
        f"Contract {_CONTRACT_PATH} does not declare a publish topic ending with "
        f"{_INFERENCE_RESPONSE_TOPIC_SUFFIX!r}. "
        "Update the contract before using HandlerInferenceIntent."
    )


TOPIC_INFERENCE_RESPONSE: str = _get_inference_response_topic()


def _merge_request_options(
    base: dict[str, Any],
    overlay: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = _merge_request_options(existing, value)
        else:
            merged[key] = value
    return merged


def _build_messages_and_request_options(
    intent: ModelInferenceIntent,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    system_prompt, prompt, configured_request_options = apply_inference_protocol(
        system_prompt=intent.system_prompt,
        prompt=intent.prompt,
        model=intent.model,
    )
    intent_request_options = getattr(intent, "provider_request_options", None) or {}
    provider_request_options = _merge_request_options(
        configured_request_options,
        intent_request_options,
    )
    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    return messages, provider_request_options


def _native_request(
    intent: ModelInferenceIntent,
) -> ModelLlmDelegationCallRequest | None:
    """The call for an address that takes Anthropic's own format only (OMN-26688 AC10).

    The catalogue row of the address says which format it takes. ``None`` is a chat
    address. The builder, the headers and the reader are those of the local call step,
    so the cloud and the user's computer send the same.
    """
    row = resolve_byok_backend_by_endpoint(intent.base_url.strip())
    if row is None or row.inference_protocol != "anthropic_messages":
        return None
    messages, options = _build_messages_and_request_options(intent)
    call = str(intent.correlation_id)
    return ModelLlmDelegationCallRequest(
        request_id=call,
        correlation_id=call,
        causation_id=call,
        model_id=intent.model,
        endpoint_ref=row.endpoint_url,
        inference_protocol=row.inference_protocol,
        system_prompt="".join(m["content"] for m in messages[:-1]),
        prompt=messages[-1]["content"],
        prompt_hash="",
        max_tokens=intent.max_tokens,
        temperature=intent.temperature,
        timeout_seconds=_resolve_effective_timeout(intent),
        response_format=intent.response_format,
        provider_request_options=options,
        extra_headers=intent.extra_headers or {},
    )


def _chat_payload(intent: ModelInferenceIntent, base_url: str) -> dict[str, Any]:
    """The chat-completions body for ``intent``, with only what this provider takes."""
    messages, provider_request_options = _build_messages_and_request_options(intent)
    # OMN-21257: the endpoint's catalogue row names the token-limit field.
    payload: dict[str, Any] = {
        "model": intent.model,
        "messages": messages,
        token_limit_field_for_endpoint(base_url): intent.max_tokens,
        "temperature": intent.temperature,
    }
    if intent.response_format is not None:
        payload["response_format"] = intent.response_format
    payload = with_reserved_slot(
        _merge_provider_request_options(payload, provider_request_options),
        endpoint_url=base_url,
        tenant_id=intent.tenant_id,
        correlation_id=str(intent.correlation_id),
    )
    return PROVIDER_REQUEST_FIELDS.handle(
        ModelProviderRequestFieldsRequest(
            endpoint_url=base_url,
            model_id=intent.model,
            provider=intent.provider,
            fields=payload,
        )
    ).fields


def _native_answer_as_chat(body: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Anthropic's answer in the chat form this step reads, and where its text was.

    One reader then judges both formats: an error, a cut answer and an empty one are
    refused as before, with the tokens that were used (OMN-26688 AC10).
    """
    content = body.get("content") or [{"type": "text", "text": ""}]
    reading = anthropic_messages.parse_messages_response({**body, "content": content})
    if reading is None:
        return body, "content"
    end = reading.stop_reason.to_finish_reason()
    known = end is not EnumProviderFinishReason.UNRECOGNISED
    finish_reason = end.value if known else body.get("stop_reason")
    chat = {
        "id": body.get("id"),
        "model": reading.served_model,
        "error": body.get("error"),
        "choices": [
            {"message": {"content": reading.content}, "finish_reason": finish_reason}
        ],
        "usage": {
            "prompt_tokens": reading.prompt_tokens,
            "completion_tokens": reading.output_tokens,
        },
    }
    return chat, reading.source_field


def _response_contract_evidence_from_sent_payload(
    intent: ModelInferenceIntent,
    payload: dict[str, Any],
) -> ModelDelegationContractEvidence | None:
    """Record only the response-contract instruction the adapter actually sent."""
    instruction = getattr(intent, "response_contract_instruction", None)
    contract_sha256 = getattr(intent, "response_contract_sha256", None)
    output_shape = getattr(intent, "response_contract_output_shape", None)
    if instruction is None:
        return None
    if not isinstance(instruction, str) or not isinstance(contract_sha256, str):
        raise ValueError("response contract intent declaration is incomplete")
    messages = payload.get("messages")
    if "system" in payload:  # Anthropic's format has the instruction beside them.
        messages = [{"content": payload["system"]}]
    content = ""
    if isinstance(messages, list) and messages and isinstance(messages[0], dict):
        first_message_content = messages[0].get("content")
        if isinstance(first_message_content, str):
            content = first_message_content
    return ModelDelegationContractEvidence(
        conveyed=instruction in content,
        validated=False,
        output_shape=output_shape,
        contract_sha256=contract_sha256,
        channel="messages[0].content",
    )


def _credential_source_for(
    api_key_ref: str | None,
    resolved_api_key: str | None,
) -> EnumCredentialSource:
    """Classify the credential this boundary actually resolved (OMN-18196).

    Axiom 9 forbids a customer route binding a house credential, and nothing
    durable recorded which one answered a given run, so the prohibition was
    unfalsifiable after the fact. This is the first-hand fact. It is derived
    from the resolution that selected the credential for THIS call, never from
    the model, the route, the tier name, or a tenant's configuration read
    afterwards -- the same model id is reachable on a customer's own key and on
    a house credential alike, which is precisely why a model name cannot stand
    in for this.

    The resolved VALUE is the discriminator, not the reference alone. A tenant
    whose registered credential was withdrawn keeps its routing overlay row
    with a blanked ``secret_ref`` (OMN-18191), so the binding still names the
    customer while carrying no reference and resolving to nothing. That call
    ran unauthenticated and is ``NONE``. Classifying on the ref alone would
    report it as ``CUSTOMER_KEY`` -- a receipt asserting a customer key
    answered a call no customer key touched.

    A value that is blank once stripped is not a credential, and is ``NONE``
    for the same reason. The resolver's emptiness test is a bare truthiness
    check that does not strip, so a stored value of spaces or tabs is treated
    as present and arrives here intact; the header built from it is ``Bearer``
    followed by nothing. Reading it as ``CUSTOMER_KEY`` would be the very
    misclassification the paragraph above says this discriminator exists to
    prevent, reached by a different route (found by the OMN-18201 lane).

    This function classifies; it does not sanitise. The value is never
    trimmed before use, so what the boundary sends is unchanged and a merely
    padded credential still reaches the provider exactly as stored. Refusing
    the call outright is a separate concern at a separate layer (OMN-18201);
    this only keeps the RECORD honest about what was resolved, which has to
    hold even for a call that refusal does not cover.
    """
    if resolved_api_key is None or not resolved_api_key.strip():
        return EnumCredentialSource.NONE
    if is_tenant_credential_ref(api_key_ref):
        return EnumCredentialSource.CUSTOMER_KEY
    return EnumCredentialSource.HOUSE


def _provenance_stamp_fields(
    intent: ModelInferenceIntent,
    credential_source: EnumCredentialSource | None,
) -> dict[str, Any]:
    """Return the route/provider/credential-source kwargs for the response.

    OMN-18079 added ``route``/``provider`` to the intent and the response and
    OMN-18172 added the provenance model, but no producer ever populated the
    pair: read live on 2026-09-11, no call site in this repo passed ``route=``
    or ``provider=`` at any stage, so every terminal carried ``None`` for both
    and the receipt clause that grades them could never be met. This helper is
    where they start carrying a value.

    ``route`` and ``provider`` are echoed from the intent: the routing
    authority declared them and the effect posted that endpoint verbatim, so
    echoing is a report of what was called, not a re-derivation.
    ``credential_source`` is NOT echoed -- it is this boundary's own finding,
    passed in by the caller from the resolution it performed.

    ``credential_source`` is ``None`` only when resolution itself never
    completed, and it is then omitted rather than guessed. A confirmed
    missing or empty binding reports ``NONE``, including when that finding
    refused the call before any provider request.

    Guarded on the response model exposing each field, mirroring
    ``_tenant_round_trip_fields``, so the effect degrades cleanly against a
    core that predates them instead of raising ``extra="forbid"`` on every
    call during a coordinated release window.
    """
    model_fields = getattr(ModelInferenceResponseData, "model_fields", {})
    stamped: dict[str, Any] = {}
    route = getattr(intent, "route", None)
    provider = getattr(intent, "provider", None)
    # route/provider are a validated pair on the response: stamp both or
    # neither, or the model raises on a half-populated provenance.
    if route and provider and "route" in model_fields and "provider" in model_fields:
        stamped["route"] = route
        stamped["provider"] = provider
    if credential_source is not None and "credential_source" in model_fields:
        stamped["credential_source"] = credential_source
    return stamped


def _resolve_api_key(api_key_ref: str | None) -> str | None:
    """Resolve an API-key reference at the provider-call effect boundary.

    Resolves the secret VALUE through the canonical ``ProtocolSecretStore``
    (OMN-12824) rather than reading ``os.environ`` directly. Fail-closed: a
    declared reference with no secret-store value raises. ``None`` reference →
    ``None`` (unauthenticated backend).
    """
    resolved = resolve_api_key(api_key_ref)
    if resolved is None:
        return None
    value = resolved.get_secret_value()
    # OMN-18201: a value that is blank once stripped is not a credential, and it
    # must not become an Authorization header. The store-side fail-closed check
    # is ``if not value``, which does NOT strip, so a stored value of spaces or
    # tabs is truthy there and arrives here intact. Building a header from it
    # sends ``Bearer`` followed by nothing -- a request the vendor answers by
    # reporting a missing Authentication header, which reads downstream as a
    # platform bug with no local trace of the real cause. Returning ``None``
    # routes it into the same refusal an absent value takes, and lets
    # ``_credential_source_for`` classify it ``NONE`` rather than as the
    # customer key the reference names.
    #
    # The value itself is never stripped before use. Trimming a registered
    # credential would silently alter it; the only judgement made here is
    # whether anything remains at all.
    if not value.strip():
        return None
    return value


def _merge_provider_request_options(
    payload: dict[str, Any],
    provider_request_options: dict[str, Any] | None,
) -> dict[str, Any]:
    if not provider_request_options:
        return payload
    reserved = _RESERVED_PROVIDER_REQUEST_KEYS.intersection(provider_request_options)
    if reserved:
        keys = ", ".join(sorted(reserved))
        raise ValueError(f"provider request options cannot override: {keys}")
    return {**payload, **provider_request_options}


def _provider_http_error_message(
    exc: httpx.HTTPStatusError, secrets: tuple[str, ...] = ()
) -> str:
    """Return a bounded provider error message with body context.

    Runtime logs previously collapsed provider 4xx responses to the generic
    httpx status text, which made Gemini/OpenAI-compatible failures impossible
    to diagnose from the typed inference-response event. The response body is
    provider-authored and should not contain request headers or API keys; keep it
    bounded anyway so the published failure stays small.
    """
    response = exc.response
    # OMN-26620 Amendment 23, item 10: no key, whatever shape, leaves in the text.
    body = scrub_secrets(response.text, secrets).strip()
    if len(body) > _MAX_PROVIDER_ERROR_BODY_CHARS:
        body = body[:_MAX_PROVIDER_ERROR_BODY_CHARS] + "...[truncated]"
    if not body:
        body = "<empty>"
    # OMN-20154: the provider's Retry-After is the authority for how long a
    # capacity refusal lasts, and this message is the only thing the
    # orchestrator receives, so the header rides in it (before the body, whose
    # text is free-form).
    # OMN-28736: a server can repeat the key in a header or in the words of the status.
    retry_after = scrub_secrets(response.headers.get("retry-after") or "", secrets)
    retry_after = retry_after.strip()
    retry_part = f"retry_after={retry_after}; " if retry_after else ""
    return (
        f"provider HTTP {response.status_code} "
        f"{scrub_secrets(response.reason_phrase, secrets)} "
        f"for {response.request.url}; {retry_part}response_body={body}"
    )


def _customer_byok_row(intent: ModelInferenceIntent) -> ModelByokProviderBackend | None:
    """The BYOK catalogue row ``intent`` is a customer route on, or ``None``."""
    if not is_tenant_credential_ref(intent.api_key_ref):
        return None
    return resolve_byok_backend_by_endpoint(intent.base_url.strip())


def _re_aim_intent(
    intent: ModelInferenceIntent,
    byok: ModelByokProviderBackend,
    api_key: str,
    *,
    exclude: tuple[str, ...],
    exclude_families_of: tuple[str, ...] = (),
) -> ModelInferenceIntent:
    """``intent`` re-aimed at the best model the key's provider list offers.

    OMN-20157. Raises :class:`ProviderRefusalError` when no model can be
    resolved: the provider refused the key's billing, lists no other preferred
    model, or could not be read. A key the provider rejects outright raises
    :class:`ProviderStatusError` with ``PROVIDER_AUTH_FAILED``.
    """
    discovery = discover_byok_model_sync(
        byok, api_key, exclude=exclude, exclude_families_of=exclude_families_of
    )
    if discovery.model is not None:
        logger.info(
            "byok model resolved from the provider's list provider=%s plan=%s "
            "model=%s (was %s) correlation_id=%s",
            byok.provider,
            byok.plan,
            discovery.model,
            intent.model,
            intent.correlation_id,
        )
        return intent.model_copy(update={"model": discovery.model})
    reason = describe_discovery_refusal(discovery)
    if discovery.outcome == "billing":
        raise ProviderRefusalError(
            EnumDelegationFailureClass.PROVIDER_BILLING,
            reason or "provider_billing",
            provider_text=provider_message_from_text(
                scrub_secrets(discovery.provider_message or "", (api_key,))
            ),
        )
    if discovery.outcome == "refused":
        raise ProviderRefusalError(
            EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
            reason or "provider_account_refused",
            provider_text=provider_message_from_text(
                scrub_secrets(discovery.provider_message or "", (api_key,))
            ),
        )
    if discovery.outcome == "rejected":
        raise ProviderStatusError(
            EnumDelegationFailureClass.PROVIDER_AUTH_FAILED,
            reason or "provider_auth_failed: 401 unauthorized",
        )
    if discovery.outcome == "no_match" and reason is not None:
        raise ProviderRefusalError(
            EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
            reason,
            provider_text=provider_message_from_text(
                scrub_secrets(discovery.provider_message or "", (api_key,))
            ),
        )
    raise ModelListUnavailableError(
        f"model list unavailable: could not read {byok.provider}'s model list at "
        f"{byok.models_url} to resolve this route's model; no request was sent"
    )


def _attempt_failure_class(exc: Exception) -> EnumDelegationFailureClass:
    """The class an attempt on the key's own list failed with (OMN-20555)."""
    if isinstance(exc, ProviderThrottledError):
        return EnumDelegationFailureClass.RATE_LIMITED
    if isinstance(exc, ProviderRefusalError):
        return exc.failure_class
    if _is_upstream_unavailable(exc):
        return EnumDelegationFailureClass.MODEL_UNAVAILABLE
    return EnumDelegationFailureClass.UNKNOWN


def _is_upstream_unavailable(exc: Exception) -> bool:
    """An aggregator's in-body upstream error in a 200 (OMN-18265, OMN-19205)."""
    return isinstance(exc, InferenceUsageError) and str(exc).startswith(
        IN_BODY_ERROR_MESSAGE_PREFIX
    )


def _resolve_effective_timeout(intent: ModelInferenceIntent) -> float:
    """Return the seconds this provider call may occupy, clamped to the ceiling.

    A ceiling, never a floor: a backend declaring 15 s still gets 15 s. What it
    refuses is a rung outliving the budget the caller is measured against, at
    the cost of the one global inference slot.
    """
    return max(1.0, min(_ceiling_seconds_for(intent), float(intent.timeout_seconds)))


def _ceiling_seconds_for(intent: ModelInferenceIntent) -> float:
    """The overlay budget of the intent's task class, read on every call.

    Refused when the overlay names none (OMN-24039).
    """
    task_type = getattr(intent, "task_type", None)
    if task_type is None:
        return require_call_ceiling_s(files=False)
    return require_call_budget_s(task_type, files=False)


def _inference_timeout_error(
    intent: ModelInferenceIntent,
    exc: httpx.TimeoutException,
    *,
    elapsed_seconds: float,
    resolved_timeout: float,
    ceiling_seconds: float,
) -> RuntimeError:
    """Log the one greppable abandonment line and return the typed failure.

    Two defects are closed here, both measured rather than argued.

    First, the pre-existing generic ``except Exception`` logged
    ``error=str(exc)``, and ``str()`` of an httpx timeout raised through the
    transport is frequently the EMPTY STRING -- so the line read
    ``HandlerInferenceIntent failed: ... error=`` and the published
    ``ModelInferenceResponseData.error_message`` was ``""``. A timeout was
    therefore indistinguishable from any other failure in the log AND reported
    no error at all on the wire.

    Second, nothing carried the elapsed time or the timeout that elapsed, so a
    300 s dead slot and a 0.1 s malformed-payload failure printed the same
    shape. ``INFERENCE_TIMEOUT_LOG_TOKEN`` is a single token one grep over
    ``docker logs omninode-runtime-effects`` finds, and the line names the
    correlation, the model, the elapsed seconds, the timeout that was enforced
    and the timeout that was requested -- the last two differing is how a
    reader sees the clamp did its job.
    """
    logger.warning(
        "%s correlation_id=%s attempt_id=%s model=%s provider=%s "
        "elapsed_seconds=%.3f resolved_timeout_seconds=%.3f "
        "requested_timeout_seconds=%s ceiling_seconds=%.3f endpoint=%s "
        "exception=%s",
        INFERENCE_TIMEOUT_LOG_TOKEN,
        intent.correlation_id,
        getattr(intent, "inference_attempt_id", None),
        intent.model,
        intent.provider,
        elapsed_seconds,
        resolved_timeout,
        intent.timeout_seconds,
        ceiling_seconds,
        intent.base_url,
        type(exc).__name__,
    )
    # The transport's own words come FIRST and verbatim: they are the only part
    # of this message the provider authored, and an existing consumer may match
    # on them. Everything after is the boundary's own measurement, which is
    # what makes the message non-empty when httpx's is empty.
    detail = str(exc).strip() or type(exc).__name__
    return RuntimeError(
        f"{detail}: provider call timed out after {elapsed_seconds:.3f}s "
        f"against a resolved timeout of {resolved_timeout:.3f}s "
        f"(requested {intent.timeout_seconds}s, overlay ceiling "
        f"{ceiling_seconds:.3f}s) for model "
        f"{intent.model} [{type(exc).__name__}]"
    )


class HandlerInferenceIntent:
    """Execute ModelInferenceIntent and return ModelInferenceResponseData.

    Receives the intent whose base_url carries the COMPLETE endpoint URL resolved
    by the routing reducer. Posts that URL VERBATIM (OMN-12815) and returns the
    response;
    the runtime dispatch-result applier publishes the returned model to
    TOPIC_INFERENCE_RESPONSE (the contract's publish_topics drives the
    auto-publish) — the handler does not publish directly.

    An LLM/transport failure is returned as a ModelInferenceResponseData with
    error_message set, so the failure is published and remains observable to the
    orchestrator (which escalates to the next tier).

    ``handle`` is the runtime dispatch entrypoint (handler_wiring resolves
    handle/handle_async, never __call__).
    """

    async def handle_async(
        self, intent: ModelInferenceIntent
    ) -> ModelInferenceResponseData:
        """Runtime dispatch entrypoint for async auto-wiring.

        ``handle`` remains the synchronous standalone/test entrypoint and uses
        the sync secret-store resolver. Runtime dispatch runs inside an active
        event loop, so invoking that sync path directly would make the resolver
        fail before the provider call. Run the sync effect in a worker thread so
        secret resolution and the blocking HTTP client stay off the runtime loop.
        """
        return await asyncio.to_thread(self.handle, intent)

    def handle(self, intent: ModelInferenceIntent) -> ModelInferenceResponseData:
        started = time.monotonic()
        call_id = str(uuid4())

        # OMN-18196: resolve the credential HERE, once, so the classification
        # and the value the call is made with come from the same resolution.
        # It stays inside the try: a declared reference with no stored value
        # fails closed in the resolver, and that failure must be returned as an
        # error response like any other so the orchestrator can escalate.
        # A confirmed missing binding reports NONE even when it refuses the
        # call. An unreadable store leaves the credential fact unknown.
        credential_source: EnumCredentialSource | None = None
        try:
            try:
                api_key = _resolve_api_key(intent.api_key_ref)
            except SecretResolutionError:
                # The resolver completed a store read and found no value.
                # Other failures leave the credential fact unknown.
                credential_source = EnumCredentialSource.NONE
                raise
            credential_source = _credential_source_for(intent.api_key_ref, api_key)
            # OMN-18201: fail closed BEFORE the request when the routing
            # authority said a credential was required and none resolved. The
            # header gate in ``_call_llm`` is a truthiness check, and on its own
            # it reads a missing credential as "this backend is
            # unauthenticated" -- correct for a local model on a customer
            # machine, and catastrophic for a cloud route whose reference went
            # missing. The two are indistinguishable here from the reference
            # alone, which is why the expectation travels on the intent. An
            # absent expectation keeps the pre-OMN-18201 behaviour, so this adds
            # a refusal and removes no existing capability. Raised inside the
            # same ``try`` as the resolution, so the refusal is returned as an
            # error response the orchestrator can act on, carrying the
            # ``credential_source`` the classifier above already assigned.
            expected = getattr(intent, "expected_credential_source", None)
            if not api_key and expected in _CREDENTIAL_REQUIRED_EXPECTATIONS:
                raise CredentialUnresolvedError(
                    expected=expected,
                    api_key_ref=intent.api_key_ref,
                    tenant_id=getattr(intent, "tenant_id", None),
                )
            return self._call_llm_on_resolved_model(
                intent,
                call_id,
                api_key=api_key,
                credential_source=credential_source,
            )
        except Exception as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            error_msg = str(exc)
            logger.warning(
                "HandlerInferenceIntent failed: model=%s correlation_id=%s "
                "tenant_id=%s error=%s",
                intent.model,
                intent.correlation_id,
                getattr(intent, "tenant_id", None),
                error_msg,
            )
            # OMN-13408: when the failure carries served usage (truncation /
            # empty-content errors where the provider still metered + reported
            # tokens), thread those real token counts onto the published
            # ModelInferenceResponseData so the orchestrator's terminal
            # delegation-failed.v1 (and its compat twin + the projection) record
            # the metered tokens and priced cost instead of defaulting to 0/0/0.
            # A transport failure carries no usage → zero fallback (unchanged).
            prompt_tokens = completion_tokens = total_tokens = 0
            if isinstance(exc, InferenceUsageError):
                prompt_tokens = exc.prompt_tokens
                completion_tokens = exc.completion_tokens
                total_tokens = exc.total_tokens
            return ModelInferenceResponseData(
                correlation_id=intent.correlation_id,
                content="",
                model_used=(
                    ""
                    if isinstance(exc, ModelAttributionMismatchError)
                    else intent.model
                ),
                llm_call_id=call_id,
                latency_ms=latency_ms,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                error_message=(
                    f"{error_msg}{PROVIDER_REFUSAL_TEXT_TAIL}{exc.provider_text}"
                    if isinstance(exc, ProviderRefusalError) and exc.provider_text
                    else error_msg
                ),
                failure_class=_wire_failure_class(exc),
                **_attempt_round_trip_fields(intent),
                **_tenant_round_trip_fields(intent),
                **_provenance_stamp_fields(intent, credential_source),
            )

    def _call_llm_on_resolved_model(
        self,
        intent: ModelInferenceIntent,
        call_id: str,
        *,
        api_key: str | None,
        credential_source: EnumCredentialSource | None,
    ) -> ModelInferenceResponseData:
        """Call the provider, resolving a customer route's model from its key.

        OMN-20157. On a customer's BYOK route (a tenant-shaped reference on an
        endpoint the BYOK catalogue declares) the model is the one the key
        resolved from the provider's own model list at registration. The
        unresolved marker is resolved here, before the call; a 404
        model-not-found is re-resolved ONCE from the same list excluding the
        failed model, and the call re-issued. OMN-20555 also re-aims a 429 or
        an aggregator's in-body upstream error ONCE, excluding the failed
        model's whole preference family. The backend and key stay the same.
        With no other listed family the first failure stands unchanged; a
        second failure names both attempts. Every house route stays one call.

        OMN-21078: where the customer chooses the model, re-aims require a
        credential that records a catalogue pick. A customer's chosen model,
        including a ``:free`` one, or one with no chooser record gets one call.
        OMN-21059: every catalogue row now has the customer choose, and a
        credential that records a catalogue pick is refused with
        BYOK_MODEL_NOT_CHOSEN before any call.
        """
        byok = _customer_byok_row(intent)
        if byok is None or not api_key:
            return self._call_llm(
                intent, call_id, api_key=api_key, credential_source=credential_source
            )
        if byok.customer_chooses_model:
            # OMN-20844: the customer chooses this provider's model. A credential
            # with none is refused rather than given a catalogue pick, and a
            # model the customer named is called once and never swapped.
            if intent.model == BYOK_MODEL_UNRESOLVED:
                raise ProviderRefusalError(
                    EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
                    model_not_chosen_message(byok.provider),
                )
            # OMN-21078: a chosen :free model matches a preference pattern;
            # the pattern is not evidence of who chose it. No record means
            # customer choice, including hosted refs and older local rows.
            # OMN-21059: a model the catalogue picked is not one the customer
            # chose, so that credential is refused like one with no model.
            if (
                resolve_local_byok_model_chooser(intent.api_key_ref)
                == MODEL_CHOSEN_BY_CATALOGUE
            ):
                raise ProviderRefusalError(
                    EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
                    model_not_chosen_message(byok.provider),
                )
            return self._call_llm(
                intent,
                call_id,
                api_key=api_key,
                credential_source=credential_source,
            )
        if intent.model == BYOK_MODEL_UNRESOLVED:
            intent = _re_aim_intent(intent, byok, api_key, exclude=())
        try:
            return self._call_llm(
                intent, call_id, api_key=api_key, credential_source=credential_source
            )
        except ProviderRefusalError as refusal:
            if (
                refusal.failure_class
                is not EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND
            ):
                raise
            try:
                retry = _re_aim_intent(intent, byok, api_key, exclude=(intent.model,))
            except (ProviderRefusalError, ModelListUnavailableError):
                # Nothing else to aim at: the provider's own 404 is the answer.
                raise refusal from None
            return self._call_llm(
                retry, call_id, api_key=api_key, credential_source=credential_source
            )
        except (ProviderThrottledError, InferenceUsageError) as first:
            # OMN-19205 on the bus path: the throttle belongs to the slug's
            # upstream, which its preference-family siblings share, so the one
            # switch leaves the whole family.
            if not isinstance(first, ProviderThrottledError) and not (
                _is_upstream_unavailable(first)
            ):
                raise
            try:
                retry = _re_aim_intent(
                    intent,
                    byok,
                    api_key,
                    exclude=(intent.model,),
                    exclude_families_of=(intent.model,),
                )
            except (ProviderRefusalError, ModelListUnavailableError):
                # Nothing else to aim at: the original provider failure stands.
                raise first from None
            try:
                return self._call_llm(
                    retry, call_id, api_key=api_key, credential_source=credential_source
                )
            except Exception as second:
                # Keep the exception's type and served usage; only the text
                # gains the attempt history.
                second.args = (
                    f"{second} | models tried on this key's own list: "
                    f"{intent.model} ({_attempt_failure_class(first).value}), "
                    f"{retry.model} ({_attempt_failure_class(second).value})",
                )
                raise

    def _call_llm(
        self,
        intent: ModelInferenceIntent,
        call_id: str,
        *,
        api_key: str | None,
        credential_source: EnumCredentialSource | None,
    ) -> ModelInferenceResponseData:
        """Call the provider, asking the same model once more after a tool call.

        OMN-18925. The second request says that no tools exist. It runs inside
        what is left of the first call's time limit; with too little left to
        hold a call, the first failure stands.
        """
        started = time.monotonic()
        limit = _resolve_effective_timeout(intent)
        try:
            return self._post_llm(
                intent, call_id, api_key=api_key, credential_source=credential_source
            )
        except UnexpectedToolFormatError:
            remaining = limit - (time.monotonic() - started)
            retry = intent.model_copy(
                update={
                    "system_prompt": with_no_tools_note(intent.system_prompt),
                    "timeout_seconds": remaining,
                }
            )
            if _resolve_effective_timeout(retry) > remaining:
                raise
            logger.warning(
                "re-asking the same model without tools after %s: model=%s "
                "remaining_seconds=%.3f correlation_id=%s",
                EnumDelegationFailureClass.UNEXPECTED_TOOL_FORMAT.value,
                intent.model,
                remaining,
                intent.correlation_id,
            )
            response = self._post_llm(
                retry, call_id, api_key=api_key, credential_source=credential_source
            )
            return response.model_copy(
                update={"latency_ms": int((time.monotonic() - started) * 1000)}
            )

    def _post_llm(
        self,
        intent: ModelInferenceIntent,
        call_id: str,
        *,
        api_key: str | None,
        credential_source: EnumCredentialSource | None,
    ) -> ModelInferenceResponseData:
        # OMN-13215: every tier (including the ceiling) executes through this single
        # canonical HTTP inference path. The endpoint URL is the COMPLETE verbatim
        # URL resolved per-tier from the routing contract + overlay. A non-HTTP
        # scheme (e.g. the deleted ``cli://`` shell-out tier) is a config-drift
        # error and fails closed — there is no subprocess fallback.
        base_url = intent.base_url.strip()
        if not base_url.lower().startswith(_SUPPORTED_URL_SCHEMES):
            raise ValueError(
                "delegation inference requires a complete HTTP(S) endpoint URL "
                f"resolved from the routing contract/overlay; got {intent.base_url!r}. "
                "Non-HTTP backends (shelled-CLI tiers) are not supported — every "
                "tier including the ceiling must declare a complete chat-completions "
                "URL (OMN-13215)."
            )

        headers: dict[str, str] = {}
        # OMN-18196: the key was resolved once by ``handle`` and passed in, so
        # the value this header is built from and the credential class stamped
        # on the response come from the SAME resolution. Resolving again here
        # would allow the two to disagree, which is exactly the failure the
        # stamped field exists to make impossible.
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if intent.extra_headers:
            headers.update(intent.extra_headers)
        native = _native_request(intent)
        if native is not None:
            headers = anthropic_messages.native_headers(native, api_key or None)
        # OMN-26688 AC10: the workspace of the key is cut from what the provider says, as
        # the key is, on each address that takes one.
        row = resolve_byok_backend_by_endpoint(base_url)
        workspace = row.workspace_header if row is not None else None
        private = tuple(said for name, said in headers.items() if name == workspace)

        # OMN-17098: fail-closed model-attribution guard, the same one OMN-16419
        # put on ``HandlerLlmDelegationCall`` and the one this handler -- the path
        # the orchestrator actually dispatches to -- never had. The served-model
        # read runs BEFORE the POST, never after, because the response body's
        # echoed ``model`` is not evidence (SGLang echoes whatever was requested).
        # ``None`` is "no evidence either way" (most cloud backends expose no
        # ``/v1/models`` at this origin) and leaves behaviour unchanged.
        # OMN-26620 Amendment 23, item 17 (AC129, fixer f7): the same guard
        # ``HandlerLlmDelegationCall._served_ids_for_call`` has. ``/v1/models`` at
        # ``scheme://host`` is a guess from the host alone, so a call that carries
        # a key is not probed: its key never goes to a URL the provider's docs did
        # not name, and ``None`` ("no evidence") never refuses the call. A keyless
        # local server is checked as before.
        # OMN-28737: a customer's own server gets the guarded task only. A key of a few
        # characters does not count as one here, and this question has no such guard.
        guarded = CUSTOMER_SERVER_CALL.handle(
            base_url,
            tenant_id=intent.tenant_id,
            api_key_ref=intent.api_key_ref,
            route=intent.route,
        )
        served_ids: frozenset[str] | None = None
        sent_keys = secrets_from_headers(headers) + private
        if not guarded and not sent_keys:
            served_ids = transport.get_served_model_ids(base_url, extra_headers=headers)
        if served_ids is not None and intent.model not in served_ids:
            served_ids = (
                transport.get_served_model_ids(
                    base_url, refresh=True, extra_headers=headers
                )
                or served_ids
            )
        if served_ids is not None and intent.model not in served_ids:
            raise ModelAttributionMismatchError(
                f"model_attribution_mismatch: configured model_name="
                f"{intent.model!r} is not in the served ids "
                f"{sorted(served_ids)!r} reported by "
                f"{transport.served_models_url(base_url)} (OMN-16419 fail-closed "
                "guard on the inference-intent path, OMN-17098 -- refusing to "
                "silently attribute this call to a model that is not running)."
                f"{_model_source_attribution(intent.model, base_url)}"
            )

        payload = (
            _chat_payload(intent, base_url)
            if native is None
            else anthropic_messages.build_messages_payload(native)
        )

        params: dict[str, str] | None = None
        if _is_self_hosted_endpoint(intent.base_url):
            correlation_id = str(intent.correlation_id)
            params = {SELF_HOSTED_CORRELATION_QUERY_PARAM: correlation_id}
            headers[SELF_HOSTED_CORRELATION_HEADER] = correlation_id
        # OMN-26688 AC15: what the provider's docs ask every client to send, as the
        # user's own computer sends it. One task is one conversation.
        headers.update(client_headers(base_url, str(intent.correlation_id)))

        ceiling_seconds = _ceiling_seconds_for(intent)
        timeout = _resolve_effective_timeout(intent)
        logger.info(
            "inference call ceiling task_type=%s ceiling_seconds=%s requested_timeout_seconds=%s resolved_timeout_seconds=%s correlation_id=%s",
            getattr(intent, "task_type", None),
            ceiling_seconds,
            intent.timeout_seconds,
            timeout,
            intent.correlation_id,
        )
        started = time.monotonic()

        # OMN-20299: the correlation query parameter is the client's, so the
        # POST below still takes ``intent.base_url`` verbatim (OMN-12815).
        # OMN-18852: httpx's per-phase timeout resets on each keep-alive chunk.
        # On 2026-10-03 OpenRouter's nvidia/nemotron-3-ultra-550b-a55b:free calls
        # took 359/502/600/958 s against the 120 s ceiling. Bound headers plus
        # body by the same absolute deadline so the next rung can run.
        deadline = started + timeout
        hook = _deadline_response_hook(deadline=deadline)

        def _post_owning_client() -> httpx.Response:
            with httpx.Client(
                timeout=timeout,
                params=params,
                event_hooks={"response": [hook]},
                **guarded,
            ) as client:
                # OMN-12815: intent.base_url carries the COMPLETE endpoint URL
                # resolved by the routing authority; post it VERBATIM — no path
                # append, no construction.
                return client.post(
                    intent.base_url,
                    json=payload,
                    headers=headers or None,
                    timeout=timeout,
                )

        # The hook above fires only when a chunk arrives, so a silent upstream
        # can outlive the deadline. The worker must own and close its client:
        # closing it on the caller thread while the abandoned worker is still
        # in SSL read frees the socket's fd number. The next file opened (the
        # SQLite claims store) takes that number, and the worker's TLS read and
        # alert land in the file (OMN-19174, 2026-10-07 and 2026-10-22).
        # Wait only for the time left; the hook ends the worker at its next chunk.
        executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="inference-call"
        )
        try:
            response = executor.submit(_post_owning_client).result(
                timeout=max(deadline - time.monotonic(), 0.0)
            )
        except FutureTimeoutError as exc:
            raise _inference_timeout_error(
                intent,
                httpx.ReadTimeout("Inference call exceeded its total deadline"),
                elapsed_seconds=time.monotonic() - started,
                resolved_timeout=timeout,
                ceiling_seconds=ceiling_seconds,
            ) from exc
        except httpx.TransportError as exc:
            # OMN-28736: httpx can name the key, as in "Illegal header value".
            said = scrub_secrets(str(exc), sent_keys)
            if not isinstance(exc, httpx.TimeoutException):
                raise type(exc)(said) from None
            exc.args = (said,)
            raise _inference_timeout_error(
                intent,
                exc,
                elapsed_seconds=time.monotonic() - started,
                resolved_timeout=timeout,
                ceiling_seconds=ceiling_seconds,
            ) from exc
        finally:
            executor.shutdown(wait=False)
        response_contract_evidence = _response_contract_evidence_from_sent_payload(
            intent, payload
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            exc.args = (scrub_secrets(str(exc), sent_keys),)
            refusal = failure_class_for_status(
                exc.response.status_code, exc.response.text
            )
            # OMN-26620 Amendment 23, item 5: ``x-should-retry: false``
            # (Anthropic, Reflection) rides in the text the bus carries.
            keep = (
                mark_do_not_retry
                if provider_said_do_not_retry(exc.response.headers)
                else str
            )
            if is_unexpected_tool_format_answer(
                exc.response.status_code, exc.response.text
            ):
                raise UnexpectedToolFormatError(
                    f"{EnumDelegationFailureClass.UNEXPECTED_TOOL_FORMAT.value}: "
                    + keep(_provider_http_error_message(exc, sent_keys))
                ) from exc
            if refusal is EnumDelegationFailureClass.RATE_LIMITED:
                raise ProviderThrottledError(
                    keep(_provider_http_error_message(exc, sent_keys))
                ) from exc
            if refusal in (
                EnumDelegationFailureClass.PROVIDER_BILLING,
                EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
                EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
            ):
                raise ProviderRefusalError(
                    refusal,
                    keep(
                        describe_provider_refusal(
                            refusal,
                            status_code=exc.response.status_code,
                            provider_text=exc.response.text,
                            model_id=intent.model,
                            secrets=sent_keys,
                        )
                    ),
                    provider_text=provider_message_from_text(
                        scrub_secrets(exc.response.text, sent_keys), sent_keys
                    ),
                ) from exc
            raise ProviderStatusError(
                _class_of_status(exc.response.status_code, refusal),
                keep(_provider_http_error_message(exc, sent_keys)),
            ) from exc
        data: dict[str, Any] = response.json()
        source_field = "choices[0].message.content"
        if native is not None:
            data, source_field = _native_answer_as_chat(data)

        # OMN-13408: parse the provider's served ``usage`` block FIRST, before any
        # truncation / empty-content / empty-choices raise. The OpenAI-compatible
        # shim returns a real usage block even when ``finish_reason=length`` or the
        # message body is blank, so the failure paths below raise InferenceUsageError
        # carrying these metered counts — the error-path response then reports the
        # real tokens consumed instead of dropping them to 0.
        prompt_tokens, completion_tokens, total_tokens = _parse_usage(data)

        # OMN-18265: an aggregating provider does not always spend an HTTP
        # status on an upstream failure. OpenRouter answers 200 with no
        # ``choices`` and a top-level ``error`` object when the model's upstream
        # provider is what broke. Read that object BEFORE the empty-choices
        # branch below: "the provider is unavailable" and "the model answered
        # with nothing" are different facts, and the orchestrator's
        # non-retryable marker set carries the second one's exact wording, so
        # reporting the second for the first turns a transient outage into a
        # terminal refusal (live: correlation c1838c39, 2026-09-12T19:11:59Z).
        # OMN-26688 AC11: an answer that broke off has its error inside the choice.
        provider_error = provider_error_from_body(data) or provider_error_from_body(
            next(iter(data.get("choices") or ()), None)
        )
        if provider_error is not None:
            raise InferenceUsageError(
                # OMN-28736: a server can repeat the key, whatever form it has.
                provider_error.as_error_message(sent_keys),
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                failure_class=_class_of_error_in_a_200(provider_error),
            )

        choices = data.get("choices") or []
        if not choices:
            raise InferenceUsageError(
                "API returned empty choices array",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )

        choice = choices[0]
        finish_reason = finish_reason_from_choice(choice)
        broken = finish_reason is EnumProviderFinishReason.ERROR or choice.get("error")
        if broken or finish_reason is EnumProviderFinishReason.CONTENT_FILTER:
            raise InferenceUsageError(
                BROKEN_OFF_MESSAGE if broken else REFUSED_BY_PROVIDER_MESSAGE,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                failure_class=EnumDelegationFailureClass.MODEL_UNAVAILABLE
                if broken
                else None,
            )
        # OMN-18278: the comparison and the refusal message both live in
        # ``omnimarket.inference.provider_finish_reason`` now. This handler and
        # ``HandlerLlmDelegationCall`` are the two effect boundaries that read a
        # provider's ``choices[]``, and writing ``== "length"`` inline here is
        # exactly how the sibling came to have no truncation check at all.
        if is_truncated_by_output_budget(finish_reason):
            answer = choice.get("message", {}).get("content")
            raise InferenceUsageError(
                TRUNCATED_RESPONSE_ERROR_MESSAGE
                if isinstance(answer, str) and answer.strip()
                else REASONING_ONLY_TRUNCATION_ERROR_MESSAGE,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )

        content_raw = choice.get("message", {}).get("content")
        if response_contract_evidence is not None and isinstance(content_raw, str):
            record = ModelDelegationRawResponse.from_provider_content(
                content_raw, source_field=source_field
            )
            # OMN-28794: the reply's own id and model name, never the requested
            # model, the served list or an id of ours. The installed record
            # decides what may be added, and an addition is validated again.
            origin = {
                name: value
                for name, value in (
                    ("provider_response_id", data.get("id")),
                    ("provider_reported_model", data.get("model")),
                )
                if name in ModelDelegationRawResponse.model_fields
                and isinstance(value, str)
                and value.strip()
            }
            if origin:
                record = ModelDelegationRawResponse.model_validate(
                    {**record.model_dump(), **origin}
                )
            response_contract_evidence = response_contract_evidence.model_copy(
                update={"raw_response": record}
            )
        content = content_raw.strip() if isinstance(content_raw, str) else ""
        if not content:
            raise InferenceUsageError(
                "API returned empty message content",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            )

        reply_id = data.get("id")

        logger.info(
            "HandlerInferenceIntent succeeded: model=%s tokens=%d latency=%dms "
            "correlation_id=%s tenant_id=%s",
            intent.model,
            total_tokens,
            latency_ms,
            intent.correlation_id,
            getattr(intent, "tenant_id", None),
        )

        return ModelInferenceResponseData(
            correlation_id=intent.correlation_id,
            content=content,
            # OMN-18079: the receipt names the model that ANSWERED. The provider's
            # own reported ``model`` wins (an aggregator that fell back to another
            # model says so there); else the live ``/v1/models`` confirmation of
            # the requested id; else unknown (""), never the requested model.
            model_used=_answering_model(data, intent.model, served_ids),
            llm_call_id=(
                reply_id if isinstance(reply_id, str) and reply_id.strip() else call_id
            ),
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            response_contract_evidence=response_contract_evidence,
            **_attempt_round_trip_fields(intent),
            **_tenant_round_trip_fields(intent),
            **_provenance_stamp_fields(intent, credential_source),
            **_reported_charge_fields(data),
            **_finish_reason_fields(
                finish_reason,
                scrub_key_values(
                    SENT_KEY_REMOVAL.cut(str(choice.get("finish_reason")), sent_keys)
                )[:64],
            ),
        )


class HandlerTenantInferenceIntent(HandlerInferenceIntent):
    """The inference handler the runtime builds: a provider call, or a call on the tenant's own machine (OMN-28107).

    An intent whose route is the tenant's own machine is never posted by a hosted runtime; it is sent to the machine on
    the bus. On the machine itself, which its settings name, the same intent is posted to the machine's own endpoint.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle_async(
        self, intent: ModelInferenceIntent
    ) -> ModelInferenceResponseData:
        if intent.route != OWN_MACHINE_ROUTE:
            return await super().handle_async(intent)
        own = await asyncio.to_thread(load_own_machine_settings, _CONTRACT_PATH)
        if own.own_machine_runtime_id == intent.provider:
            return await super().handle_async(
                intent.model_copy(
                    update={
                        "base_url": own.own_machine_endpoint_url,
                        "api_key_ref": None,
                    }
                )
            )
        return await ask_own_machine(
            intent,
            container=self._container,
            request_topic=contract_topic_of_payload(
                _CONTRACT_PATH, ModelInferenceIntent
            ),
            limit_s=await asyncio.to_thread(_resolve_effective_timeout, intent),
        )


__all__ = [
    "CREDENTIAL_UNRESOLVED_ONEX_CODE",
    "CredentialUnresolvedError",
    "HandlerInferenceIntent",
    "HandlerTenantInferenceIntent",
    "InferenceUsageError",
    "ModelAttributionMismatchError",
]
