# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every model a customer's key can use, with the details a picker shows (OMN-23413).

:mod:`byok_model_discovery` reads a provider's list-models endpoint to pick one
preferred model. A model picker needs the whole list, with what the provider
publishes about each model: its display name, context window and price per
million tokens (OpenRouter publishes all three; Google publishes a display name,
token limits and whether it thinks; Anthropic a display name, limits and
capabilities; Reflection limits, input kinds and reasoning; Hopscotch all of it
in a ``uniblock`` block; OpenCode all of it, with a type and a free tier only
OpenCode itself may use; OpenAI publishes ids only, so nothing is invented for
it). Each shape is the provider's own docs, read 2026-11-26 (OMN-26688).

The read is the same one discovery makes: one GET to the catalogue row's
``models_url`` with the key in the one header the row's ``models_auth`` names.
The key is never logged, stored or returned; a provider's message is scrubbed of
credential shapes before it is returned.
"""

from __future__ import annotations

import re
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.routing import byok_model_discovery as discovery
from omnimarket.handlers.routing.byok_provider_backends import (
    ModelByokProviderBackend,
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.provider_client_headers import client_headers
from omnimarket.inference.provider_response_error import (
    failure_class_for_status,
    provider_message_from_text,
    provider_refusal_kind,
)

_PER_MILLION = 1_000_000

#: The most pages one list read follows. Google and Anthropic send up to 1000
#: models a page when asked, so this is far past any real list; a provider that
#: keeps saying there is more past it is answered as inconclusive, not trusted.
MAX_LIST_PAGES = 20


class ModelByokListedModel(BaseModel):
    """One model on a key's list. A detail the provider does not publish is None."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    context_tokens: int | None = None
    max_output_tokens: int | None = None
    input_usd_per_million: float | None = None
    output_usd_per_million: float | None = None
    # What the provider's row says the model takes; empty when it says nothing.
    supported_parameters: tuple[str, ...] = ()
    input_modalities: tuple[str, ...] = ()


class ModelByokModelListing(BaseModel):
    """A provider's model list for one key. Never carries the key.

    ``outcome``: ``listed`` (the list was read; it may still be empty),
    ``rejected`` (the key was refused), ``billing`` (refused on billing),
    ``refused`` (the provider accepted the key and refused the account;
    ``refusal`` says why: moderation, subscription, suspended or refused),
    ``unsupported`` (the provider has no list to read), ``inconclusive``
    (anything else: a timeout, a 5xx, an unreadable body).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    outcome: Literal[
        "listed", "rejected", "billing", "refused", "unsupported", "inconclusive"
    ]
    models: tuple[ModelByokListedModel, ...] = ()
    message: str | None = None
    #: OMN-26620 Amendment 23, item 5: which account refusal ``refused`` was.
    refusal: str | None = None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _per_million(value: Any) -> float | None:
    """A per-token price string as dollars per million; a negative price
    (OpenRouter's "varies") or an unreadable one is None, not zero."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number * _PER_MILLION, 6) if number >= 0 else None


def _entries(body: Any) -> list[dict[str, Any]]:
    if not isinstance(body, dict):
        return []
    entries = body.get("data")
    if not isinstance(entries, list):
        entries = body.get("models")
    return (
        [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
    )


def _strings(value: Any) -> tuple[str, ...]:
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return tuple(value)
    return ()


def _whole(value: Any) -> int | None:
    """A whole number of tokens as JSON states one: a bool, a fraction, a text
    number, zero or below is not one."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


#: Hopscotch's capability words (features/model-capabilities) -> what the
#: provider's row says the model takes. Only the word "yes" counts: "no" and
#: "unknown" are non-empty strings, and "unknown is not no".
_SAID_PARAMETERS = {"tools": "tools", "json_mode": "response_format"}
_SAID_INPUTS = {"vision": "image", "audio": "audio"}


def _rate(block: dict[str, Any], field: str) -> float | None:
    """Hopscotch's rate, "thousandths of the currency unit per million tokens"
    in the entry's ``currency_code`` (api-reference/models/list-models), as
    dollars per million. Only a USD rate is dollars; a missing rate (a model
    priced per unit) is unknown, never free."""
    currency = block.get("currency_code")
    if not isinstance(currency, str) or currency.upper() != "USD":
        return None
    value = block.get(field)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return round(value / 1000, 6)


def _object(entry: dict[str, Any], field: str) -> dict[str, Any]:
    """The JSON object ``entry`` states under ``field``, or an empty one."""
    value = entry.get(field)
    return value if isinstance(value, dict) else {}


def _said(block: dict[str, Any], words: dict[str, str]) -> tuple[str, ...]:
    stated = _object(block, "capabilities")
    return tuple(name for word, name in words.items() if stated.get(word) == "yes")


#: Anthropic's capabilities (platform.claude.com/docs/en/api/models-list),
#: each ``{"supported": bool}`` or null -> what the row says the model takes.
_ANTHROPIC_PARAMETERS = {
    "structured_outputs": "structured_outputs",
    "thinking": "reasoning",
}
_ANTHROPIC_INPUTS = {"image_input": "image", "pdf_input": "file"}


def _supported(entry: dict[str, Any], names: dict[str, str]) -> tuple[str, ...]:
    """Anthropic's capability objects: only ``supported`` exactly true counts."""
    stated = _object(entry, "capabilities")
    return tuple(
        name
        for key, name in names.items()
        if isinstance(stated.get(key), dict) and stated[key].get("supported") is True
    )


def _reasons(entry: dict[str, Any]) -> tuple[str, ...]:
    """Reflection states a ``reasoning`` object for a model that reasons; Google
    states ``thinking: true``. Neither is a yes in any other shape."""
    if isinstance(entry.get("reasoning"), dict) or entry.get("thinking") is True:
        return ("reasoning",)
    return ()


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _next_page(base: str, body: Any) -> str | None:
    """The next page of a list, as its provider continues one: Google's
    ``nextPageToken`` as ``pageToken``; Anthropic's ``has_more`` with
    ``last_id`` as ``after_id``. None when the answer says it is the last."""
    if not isinstance(body, dict):
        return None
    token = body.get("nextPageToken")
    if isinstance(token, str) and token:
        return str(httpx.URL(base).copy_set_param("pageToken", token))
    last = body.get("last_id")
    if body.get("has_more") is True and isinstance(last, str) and last:
        return str(httpx.URL(base).copy_set_param("after_id", last))
    return None


def _says_more(body: Any) -> bool:
    """A page that says more follow (``has_more`` true), whether or not it
    names where they continue."""
    return isinstance(body, dict) and body.get("has_more") is True


#: OpenCode's capability objects, each ``{"supported": bool}``.
_OPENCODE_PARAMETERS = {"tools": "tools", "reasoning": "reasoning"}
#: OpenCode's input media types, as the words the other lists use.
_MEDIA_WORDS = {
    "text": "text",
    "image": "image",
    "audio": "audio",
    "application": "file",
}


def _opencode_price(entry: dict[str, Any], side: str) -> float | None:
    """``cost.text.<side>.price``: USD per 1M tokens (the docs' pricing). A
    price OpenCode does not state is unknown, never free."""
    price = _object(_object(_object(entry, "cost"), "text"), side).get("price")
    if isinstance(price, bool) or not isinstance(price, int | float) or price < 0:
        return None
    return round(float(price), 6)


def _opencode_inputs(entry: dict[str, Any]) -> tuple[str, ...]:
    """``modalities.input`` media types ("image/png") as words ("image")."""
    words: list[str] = []
    for media in _strings(_object(entry, "modalities").get("input")):
        word = _MEDIA_WORDS.get(media.split("/", 1)[0])
        if word is not None and word not in words:
            words.append(word)
    return tuple(words)


def _opencode_parameters(entry: dict[str, Any]) -> tuple[str, ...]:
    said = _supported(entry, _OPENCODE_PARAMETERS)
    if _object(entry, "capabilities").get("structured_output") is True:
        said += ("structured_outputs",)
    return said


def from_opencode(entry: dict[str, Any]) -> bool:
    """An entry of OpenCode's list. Its page names the field ``api``
    (opencode.ai/docs/console/api/models, read 2026-12-30); its lists also carry
    ``recommended_api``, which the page does not name. Another provider may have
    an ``api`` too, so that field counts only with OpenCode as the owner."""
    return "recommended_api" in entry or (
        "api" in entry and entry.get("owned_by") == "opencode"
    )


def opencode_usable(entry: dict[str, Any]) -> bool:
    """A paid chat model: "Free-tier chat models are only available from within
    OpenCode. Other harnesses receive HTTP 403 for those models"; embedding,
    image, video, realtime and decision models do not chat."""
    return entry.get("type") == "chat" and {
        _opencode_price(entry, "input"),
        _opencode_price(entry, "output"),
    } != {0}


def _chats(entry: dict[str, Any]) -> bool:
    """Google names what a model does in ``supportedGenerationMethods``; one
    that names some, none of them generateContent, cannot chat. Anthropic
    names a lifecycle (OMN-26620 Amendment 23, item 13): only an active model, or
    one that names none, is offered (platform.claude.com/docs/en/api/models-list)."""
    if entry.get("lifecycle", "active") != "active":
        return False
    methods = entry.get("supportedGenerationMethods")
    if isinstance(methods, list) and methods:
        return "generateContent" in methods
    return True


def cannot_chat(backend: ModelByokProviderBackend, model_id: str) -> bool:
    """An id of a kind or a model (or its dated snapshot) that ``not_chat`` names;
    never a fine-tuned one (``ft:<model>:<its owner's words>``)."""
    said = backend.not_chat
    if said is None or ":" in model_id:
        return False
    model = re.sub(r"-[0-9]{4}-[0-9]{2}-[0-9]{2}$", "", model_id)
    return model in said.models or not said.kinds.isdisjoint(model.split("-"))


def _listed(entry: dict[str, Any]) -> ModelByokListedModel | None:
    if not _chats(entry):
        return None
    raw = _text(entry.get("id") or entry.get("name"))
    if raw is None:
        return None
    model_id = raw.removeprefix("models/")
    pricing = _object(entry, "pricing")
    top = _object(entry, "top_provider")
    arch = _object(entry, "architecture")
    block = _object(entry, "uniblock")  # Hopscotch (OMN-26688)
    if from_opencode(entry):
        return _opencode_listed(model_id, entry) if opencode_usable(entry) else None
    label = (
        entry.get("displayName")
        or (entry.get("name") if "id" in entry else None)
        or _text(entry.get("display_name"))  # Anthropic
        or _text(block.get("display_name"))  # Hopscotch
    )
    return ModelByokListedModel(
        id=model_id,
        name=str(label).strip() if label else model_id,
        context_tokens=_positive_int(
            entry.get("context_length")
            or top.get("context_length")
            or entry.get("inputTokenLimit")
        )
        or _whole(entry.get("max_input_tokens"))  # Anthropic
        or _whole(block.get("context_window_tokens")),
        max_output_tokens=_positive_int(entry.get("max_output_tokens"))
        or _positive_int(entry.get("outputTokenLimit"))
        or _positive_int(top.get("max_completion_tokens"))
        or _whole(entry.get("max_tokens"))  # Anthropic
        or _whole(block.get("max_output_tokens")),
        input_usd_per_million=_per_million(pricing.get("prompt"))
        if "prompt" in pricing
        else _rate(block, "input_rate_thousandths"),
        output_usd_per_million=_per_million(pricing.get("completion"))
        if "completion" in pricing
        else _rate(block, "output_rate_thousandths"),
        supported_parameters=_strings(entry.get("supported_parameters"))
        or (
            _said(block, _SAID_PARAMETERS)
            + _supported(entry, _ANTHROPIC_PARAMETERS)
            + _reasons(entry)
        ),
        input_modalities=_strings(arch.get("input_modalities"))
        or _strings(entry.get("input_modalities"))  # Reflection
        or _said(block, _SAID_INPUTS) + _supported(entry, _ANTHROPIC_INPUTS),
    )


def _opencode_listed(model_id: str, entry: dict[str, Any]) -> ModelByokListedModel:
    """One OpenCode entry, every detail as its list states it (OMN-26688)."""
    limit = _object(entry, "limit")
    return ModelByokListedModel(
        id=model_id,
        name=_text(entry.get("name")) or model_id,
        context_tokens=_whole(limit.get("context")),
        max_output_tokens=_whole(limit.get("output")),
        input_usd_per_million=_opencode_price(entry, "input"),
        output_usd_per_million=_opencode_price(entry, "output"),
        supported_parameters=_opencode_parameters(entry),
        input_modalities=_opencode_inputs(entry),
    )


def list_byok_models(
    provider: str,
    api_key: str | SecretStr,
    *,
    get: discovery.GetJson | None = None,
) -> ModelByokModelListing:
    """Read ``provider``'s list-models endpoint with ``api_key``; every model, sorted.

    ``get`` is looked up at CALL time when omitted, so the test suite's guard
    on :func:`byok_model_discovery.get_models_json` also covers this read.
    """
    backend = resolve_byok_provider_backend(provider)
    if backend is None or backend.endpoint_from_registration or not backend.models_url:
        return ModelByokModelListing(
            provider=provider,
            outcome="unsupported",
            message=f"{provider} has no model list to read; type the model id instead.",
        )
    secret = api_key.get_secret_value() if isinstance(api_key, SecretStr) else api_key
    if not secret.strip():
        return ModelByokModelListing(
            provider=provider, outcome="rejected", message="enter an API key first"
        )
    fetch = get if get is not None else discovery.get_models_json
    headers = {
        **discovery.models_request_headers(backend, secret.strip()),
        **client_headers(backend.models_url, None),  # OMN-26688
    }
    bodies: list[Any] = []
    url: str | None = backend.models_url
    read: set[str] = set()
    try:
        # Every page, as the provider continues its list (OMN-26688, D5-D6).
        while url is not None and url not in read:
            if len(read) == MAX_LIST_PAGES:
                return ModelByokModelListing(
                    provider=provider,
                    outcome="inconclusive",
                    message=(
                        f"{provider} kept listing past {MAX_LIST_PAGES} pages; "
                        "try again"
                    ),
                )
            read.add(url)
            body = fetch(
                url=url,
                timeout_seconds=discovery.DISCOVERY_TIMEOUT_SECONDS,
                extra_headers=headers,
            )
            bodies.append(body)
            url = _next_page(backend.models_url, body)
            if url is None and _says_more(body):
                # More was promised with no way to ask for it: a part of the
                # list is not the whole list (OMN-26688, D6).
                return ModelByokModelListing(
                    provider=provider,
                    outcome="inconclusive",
                    message=f"{provider} listed only part of its models; try again",
                )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        text = exc.response.text if isinstance(exc.response.text, str) else ""
        failure = failure_class_for_status(status, text)
        named: dict[object, Literal["rejected", "billing", "refused"]] = {
            EnumDelegationFailureClass.PROVIDER_AUTH_FAILED: "rejected",
            EnumDelegationFailureClass.PROVIDER_BILLING: "billing",
            EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED: "refused",
        }
        outcome = named.get(failure, "inconclusive")
        message = provider_message_from_text(text, (secret,)) or f"HTTP {status}"
        return ModelByokModelListing(
            provider=provider,
            outcome=outcome,
            message=message.replace(secret.strip(), "[key]"),
            refusal=provider_refusal_kind(status, text)
            if outcome == "refused"
            else None,
        )
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        # The class name only: an exception's text can echo the request.
        return ModelByokModelListing(
            provider=provider,
            outcome="inconclusive",
            message=f"could not read the model list ({type(exc).__name__}); try again",
        )
    entries = [e for body in bodies for e in _entries(body)]
    found = [m for e in entries if (m := _listed(e))]
    unique: dict[str, ModelByokListedModel] = {}
    for model in (m for m in found if not cannot_chat(backend, m.id)):
        unique.setdefault(model.id, model)
    nothing = "the provider listed no models for this key"
    if found:
        nothing = "the provider listed only models that cannot chat for this key"
    elif any(_text(e.get("id") or e.get("name")) for e in entries):
        nothing = "This key lists no model that onex can use."
    return ModelByokModelListing(
        provider=provider,
        outcome="listed",
        models=tuple(sorted(unique.values(), key=lambda m: m.id.lower())),
        message=None if unique else nothing,
    )
