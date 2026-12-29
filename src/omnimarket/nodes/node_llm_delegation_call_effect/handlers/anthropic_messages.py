# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The native Anthropic Messages wire format for the delegation call effect (OMN-20910).

``HandlerLlmDelegationCall`` posts one request and reads one reply. For the
``anthropic_messages`` protocol this module builds the request body from the
typed call request and parses the reply into a typed reading; the handler keeps
the transport, the error classification and the telemetry, so there is one
sanctioned model caller and not two.

The request is described as blocks so the prompt cache can hold a prefix:
tools, then system, then messages. A block with ``cache_ttl`` ends a cached
prefix. The reply carries the provider's own ``stop_reason`` and its measured
cache usage, which are returned typed and never inferred.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from omnimarket.enums.enum_anthropic_stop_reason import EnumAnthropicStopReason
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.prompt_text_block import (
    ModelPromptMessage,
    ModelPromptTextBlock,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_anthropic_messages_reading import (
    ModelAnthropicMessagesReading,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_reply_charge_evidence import (
    ModelReplyChargeEvidence,
)

ANTHROPIC_VERSION = "2023-06-01"
#: The credential header of the native API. The key is attached at the effect
#: boundary only, never carried on a request.
API_KEY_HEADER = "x-api-key"
VERSION_HEADER = "anthropic-version"
#: What ``response_format`` ``json_object`` becomes (OMN-26688). The API has no JSON
#: mode without a schema and rejects the OpenAI field, so the model is asked in words:
#: best effort, nothing enforces it.
JSON_OBJECT_INSTRUCTION = (
    "Answer with one JSON object only, with no other text and no code fence."
)
#: Request options a local chat server takes and the Messages API rejects with
#: HTTP 400 ``invalid_request_error``. The class sampling overlay writes them for
#: every backend, so the one place the native body is built drops them.
UNSUPPORTED_OPTION_KEYS = frozenset(
    {
        "chat_template_kwargs",
        "top_p",
        "top_k",
        "min_p",
        "presence_penalty",
        "repetition_penalty",
        "thinking_token_budget",
        "thinking_budget_tokens",
    }
)


def _native_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """``options`` as the Messages API takes them.

    A class's thinking-off setting (``chat_template_kwargs.enable_thinking`` false)
    becomes the native ``thinking`` field, as in the Claude review gateway; a
    ``thinking`` the caller set itself is kept.
    """
    native = {k: v for k, v in options.items() if k not in UNSUPPORTED_OPTION_KEYS}
    template_kwargs = options.get("chat_template_kwargs")
    if (
        "thinking" not in native
        and isinstance(template_kwargs, Mapping)
        and template_kwargs.get("enable_thinking") is False
    ):
        native["thinking"] = {"type": "disabled"}
    return native


def _text_block(block: ModelPromptTextBlock) -> dict[str, Any]:
    wire: dict[str, Any] = {"type": "text", "text": block.text}
    if block.cache_ttl is not None:
        wire["cache_control"] = {"type": "ephemeral", "ttl": block.cache_ttl}
    return wire


def _message(message: ModelPromptMessage) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": [_text_block(block) for block in message.blocks],
    }


def build_messages_payload(request: ModelLlmDelegationCallRequest) -> dict[str, Any]:
    """The ``/v1/messages`` body for ``request``.

    Blocks are sent as given, in order; a plain ``prompt`` and ``system_prompt``
    become one user message and one system string. ``provider_request_options``
    are merged last, as on the chat path, minus the keys the Messages API
    rejects (``UNSUPPORTED_OPTION_KEYS``). A ``response_format``, which the request
    model admits only as ``json_object`` on a plain prompt, ends the system string
    as ``JSON_OBJECT_INSTRUCTION`` and is not sent itself.
    """
    payload: dict[str, Any] = {
        "model": request.model_id,
        "max_tokens": request.max_tokens,
    }
    # OMN-26620 Amendment 23, item 13: current Claude models reject a sampling
    # parameter other than the default ("Omit them from request payloads",
    # platform.claude.com/docs/en/build-with-claude/working-with-messages), so a
    # claude-* model gets none; any other model keeps the request's value.
    if not request.model_id.lower().startswith("claude-"):
        payload["temperature"] = request.temperature
    if request.messages:
        payload["messages"] = [_message(m) for m in request.messages]
        if request.system_blocks:
            payload["system"] = [_text_block(b) for b in request.system_blocks]
    else:
        payload["messages"] = [{"role": "user", "content": request.prompt}]
        wish = JSON_OBJECT_INSTRUCTION if request.response_format else None
        if system := "\n\n".join(filter(None, (request.system_prompt, wish))):
            payload["system"] = system
    if request.tool_schema is not None:
        payload["tools"] = [request.tool_schema]
    if request.tool_choice is not None:
        payload["tool_choice"] = request.tool_choice
    return payload | _native_options(request.provider_request_options)


def native_headers(
    request: ModelLlmDelegationCallRequest, api_key: str | None
) -> dict[str, str]:
    """Request headers: the static ones, the non-secret provider ones, the key."""
    headers = {
        VERSION_HEADER: ANTHROPIC_VERSION,
        **request.extra_headers,
        **request.provider_headers,
    }
    if api_key is not None:
        headers[API_KEY_HEADER] = api_key
    return headers


def token_count(value: object) -> int | None:
    """``value`` when it is a whole number of tokens, else None: unknown, not zero."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _int(value: object) -> int:
    return token_count(value) or 0


def counts_are_measured(usage: object) -> bool:
    """Whether every count of a native reply's ``usage`` can be used as measured.

    Both token counts must be there. A cache count may be absent or null, which is how
    the provider says there was none; one that is there and malformed is unknown.
    """
    if not isinstance(usage, Mapping):
        return False
    split = usage.get("cache_creation")
    optional = [
        usage.get("cache_creation_input_tokens"),
        usage.get("cache_read_input_tokens"),
    ]
    if isinstance(split, Mapping):
        optional += [
            split.get("ephemeral_5m_input_tokens"),
            split.get("ephemeral_1h_input_tokens"),
        ]
    elif split is not None:
        return False
    return all(
        token_count(usage.get(name)) is not None
        for name in ("input_tokens", "output_tokens")
    ) and all(value is None or token_count(value) is not None for value in optional)


def charge_evidence(body: Mapping[str, Any]) -> ModelReplyChargeEvidence:
    """What the reply says of its charge beside the token counts (OMN-27099)."""
    usage_raw = body.get("usage")
    usage: Mapping[str, Any] = usage_raw if isinstance(usage_raw, Mapping) else {}
    split_raw = usage.get("cache_creation")
    split: Mapping[str, Any] = split_raw if isinstance(split_raw, Mapping) else {}
    model, geo = body.get("model"), usage.get("inference_geo")
    return ModelReplyChargeEvidence(
        model=model if isinstance(model, str) else None,
        inference_geo=None if geo is None else str(geo),
        unsplit_cache_write_tokens=max(
            0,
            _int(usage.get("cache_creation_input_tokens"))
            - _int(split.get("ephemeral_5m_input_tokens"))
            - _int(split.get("ephemeral_1h_input_tokens")),
        ),
    )


def _cache_creation(usage: Mapping[str, Any]) -> tuple[int, int, int]:
    """(total, 5-minute, 1-hour) tokens written to the cache by this call.

    The provider reports the total, and where it can the split by TTL under
    ``cache_creation``. A total with no split is a 5-minute write: that is the
    default TTL a breakpoint without a TTL gets, and attributing it to the
    cheaper multiplier is the conservative reading of an unsplit number.
    """
    total = _int(usage.get("cache_creation_input_tokens"))
    detail = usage.get("cache_creation")
    if isinstance(detail, Mapping):
        five = _int(detail.get("ephemeral_5m_input_tokens"))
        hour = _int(detail.get("ephemeral_1h_input_tokens"))
        if five + hour > 0:
            return max(total, five + hour), five, hour
    return total, total, 0


def _blocks_text(content: Sequence[Any]) -> tuple[str, str]:
    """(text, source_field) of a reply: a tool's input if one was used, else the text."""
    for block in content:
        if isinstance(block, Mapping) and block.get("type") == "tool_use":
            tool_input = block.get("input")
            return json.dumps(tool_input, separators=(",", ":")), "content[].input"
    text = "".join(
        str(block.get("text", ""))
        for block in content
        if isinstance(block, Mapping) and block.get("type") == "text"
    )
    return text, "content[].text"


def parse_messages_response(
    body: Mapping[str, Any],
) -> ModelAnthropicMessagesReading | None:
    """Read a ``/v1/messages`` reply, or ``None`` when it carries no content array."""
    content = body.get("content")
    if not isinstance(content, list) or not content:
        return None
    text, source_field = _blocks_text(content)
    usage_raw = body.get("usage")
    usage: Mapping[str, Any] = usage_raw if isinstance(usage_raw, Mapping) else {}
    created, created_5m, created_1h = _cache_creation(usage)
    served = body.get("model")
    return ModelAnthropicMessagesReading(
        content=text,
        source_field=source_field,
        stop_reason=EnumAnthropicStopReason.parse(body.get("stop_reason")),
        served_model=served if isinstance(served, str) and served else None,
        input_tokens=_int(usage.get("input_tokens")),
        output_tokens=_int(usage.get("output_tokens")),
        cache_creation_5m_input_tokens=created_5m,
        cache_creation_1h_input_tokens=created_1h,
        cache_creation_input_tokens=created,
        cache_read_input_tokens=_int(usage.get("cache_read_input_tokens")),
    )


__all__ = [
    "ANTHROPIC_VERSION",
    "API_KEY_HEADER",
    "VERSION_HEADER",
    "ModelAnthropicMessagesReading",
    "build_messages_payload",
    "charge_evidence",
    "counts_are_measured",
    "native_headers",
    "parse_messages_response",
    "token_count",
]
