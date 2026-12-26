# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether one outbound model request can think without end, and how to stop it.

A model that reasons before it answers shares its output-token cap between the
thinking and the answer. A request that neither switches thinking off nor bounds
it can spend the whole cap on thinking and return no answer text (OMN-28277).

This module holds the request-shaping side of that: applying the settings
store's sampling values to a request, reading whether a request has thinking off
or bounded, switching it off, and naming every rung of a routing ladder that has
neither. It holds no token number: a bound is a value of the settings store.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.inference.protocol_config import apply_inference_protocol
from omnimarket.inference.provider_finish_reason import (
    TRUNCATED_RESPONSE_ERROR_MESSAGE,
)
from omnimarket.models.delegation.wire import ModelDelegationConfig
from omnimarket.models.model_delegation_code_budget import ModelClassSampling

#: The request fields that bound thinking: vLLM reads the first, llama.cpp the second.
THINKING_BUDGET_KEYS: tuple[str, ...] = (
    "thinking_token_budget",
    "thinking_budget_tokens",
)

#: The effect boundary's refusal message when the cut reply held no answer text:
#: a model that reasons spent the whole budget before it wrote any (OMN-28277).
#: It begins with the truncation message, so it classifies and climbs the same way.
REASONING_ONLY_TRUNCATION_ERROR_MESSAGE = (
    f"{TRUNCATED_RESPONSE_ERROR_MESSAGE} with no answer text "
    "(the output-token budget was spent on reasoning)"
)

#: The tier of a ladder whose rungs are served by the operator's own model servers.
SELF_SERVED_TIER = "local"


def apply_class_sampling(
    provider_request_options: Mapping[str, Any],
    outbound_prompt: str,
    sampling: ModelClassSampling,
) -> tuple[dict[str, Any], str]:
    """The profile's request options and prompt with the overlay's sampling values over them (OMN-24061).

    Returns new objects; the options passed in are never changed. A value the overlay
    does not name is not sent. When the overlay turns thinking on, the profile's
    ``/no_think`` soft switch is taken off the prompt so the two cannot contradict.
    """
    options = dict(provider_request_options)
    if sampling.enable_thinking is not None:
        options["chat_template_kwargs"] = {
            **options.get("chat_template_kwargs", {}),
            "enable_thinking": sampling.enable_thinking,
        }
    if sampling.thinking_token_budget is not None:
        for name in THINKING_BUDGET_KEYS:
            options[name] = sampling.thinking_token_budget
    for name in ("top_p", "top_k", "min_p", "presence_penalty", "repetition_penalty"):
        value = getattr(sampling, name)
        if value is not None:
            options[name] = value
    prompt = outbound_prompt
    if sampling.enable_thinking is True:
        prompt = prompt.removeprefix("/no_think\n")
    return options, prompt


def thinking_is_off(provider_request_options: Mapping[str, Any] | None) -> bool:
    """Whether the request switches the model's thinking off."""
    kwargs = (provider_request_options or {}).get("chat_template_kwargs")
    return isinstance(kwargs, Mapping) and kwargs.get("enable_thinking") is False


def thinking_is_bounded(provider_request_options: Mapping[str, Any] | None) -> bool:
    """Whether the request bounds the tokens the model may spend thinking."""
    options = provider_request_options or {}
    return any(name in options for name in THINKING_BUDGET_KEYS)


def with_thinking_off(
    provider_request_options: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The request options with thinking switched off and no thinking value left beside it."""
    options = {
        name: value
        for name, value in (provider_request_options or {}).items()
        if name not in THINKING_BUDGET_KEYS and name != "reasoning_effort"
    }
    options["chat_template_kwargs"] = {
        **options.get("chat_template_kwargs", {}),
        "enable_thinking": False,
    }
    return options


def thinking_spent_the_answer(
    content: str | None,
    finish_reason: EnumProviderFinishReason,
    output_tokens: int,
) -> bool:
    """Whether a reply has no answer text although its output budget was spent."""
    if (content or "").strip():
        return False
    return finish_reason is EnumProviderFinishReason.LENGTH or output_tokens > 0


def unbounded_thinking_rungs(
    config: ModelDelegationConfig,
    *,
    served_models: Mapping[str, str],
    scoped_sampling: Callable[[str, str], ModelClassSampling | None],
) -> list[tuple[str, str, str]]:
    """Every ``(task class, backend, model)`` of the self-served ladder that can think without end.

    Every rung of the self-served tier is taken to be able to think: nothing a
    ladder declares says otherwise, and a model that does not think loses
    nothing by an entry that switches thinking off. A rung is covered when the
    request its task class sends has thinking off or bounded, from its protocol
    profile or from the settings store's entry for that task class and model,
    which are the two sources every delegation path applies. ``served_models``
    names the model a backend really serves where it differs from the rung's id.
    """
    uncovered: list[tuple[str, str, str]] = []
    for tier in config.tiers:
        if tier.name != SELF_SERVED_TIER:
            continue
        for rung in tier.models:
            model = served_models.get(rung.backend_ref) or rung.id
            for task_class in rung.use_for:
                _, _, options = apply_inference_protocol(
                    system_prompt="",
                    prompt="",
                    model=model,
                    task_type=task_class,
                    backend_id=rung.backend_ref,
                )
                sampling = scoped_sampling(task_class, model)
                if sampling is not None:
                    options, _ = apply_class_sampling(options, "", sampling)
                if not (thinking_is_off(options) or thinking_is_bounded(options)):
                    uncovered.append((task_class, rung.backend_ref, model))
    return uncovered


__all__ = [
    "REASONING_ONLY_TRUNCATION_ERROR_MESSAGE",
    "SELF_SERVED_TIER",
    "THINKING_BUDGET_KEYS",
    "apply_class_sampling",
    "thinking_is_bounded",
    "thinking_is_off",
    "thinking_spent_the_answer",
    "unbounded_thinking_rungs",
    "with_thinking_off",
]
