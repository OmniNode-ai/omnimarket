# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Why an OpenAI-compatible provider stopped generating (OMN-18278)."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumProviderFinishReason(StrEnum):
    """The ``choices[].finish_reason`` an OpenAI-compatible provider reported.

    ``ABSENT`` and ``UNRECOGNISED`` are deliberately two members rather than
    one. "The provider reported nothing" and "the provider reported something
    this contract does not model" are different facts about the wire, and
    collapsing them would make a newly-introduced vendor value indistinguishable
    from a field that was never sent. Neither one is evidence that the response
    completed: only :attr:`STOP` says that, and only :attr:`LENGTH` says the
    output budget cut the model off mid-generation.
    """

    STOP = "stop"
    """The model emitted its own stop condition: the answer is finished."""

    LENGTH = "length"
    """The output-token budget ran out before the model finished."""

    CONTENT_FILTER = "content_filter"
    """The provider's own safety filter halted generation."""

    ERROR = "error"
    """The call failed half way; the text is what came before."""

    TOOL_CALLS = "tool_calls"
    """The model stopped to call a tool."""

    FUNCTION_CALL = "function_call"
    """The legacy single-function form of :attr:`TOOL_CALLS`."""

    ABSENT = "absent"
    """The provider's choice carried no ``finish_reason`` field at all."""

    UNRECOGNISED = "unrecognised"
    """The provider reported a reason this contract does not model."""


#: Every end word that is known, with those of single providers (OMN-26688 AC11):
#: Z.AI's ``network_error`` and ``sensitive`` (docs.z.ai/api-reference/llm/chat-completion),
#: Z.AI's and Anthropic's ``model_context_window_exceeded``, OpenRouter's ``error``.
END_WORDS: dict[str, EnumProviderFinishReason] = {
    "stop": EnumProviderFinishReason.STOP,
    "length": EnumProviderFinishReason.LENGTH,
    "model_context_window_exceeded": EnumProviderFinishReason.LENGTH,
    "content_filter": EnumProviderFinishReason.CONTENT_FILTER,
    "sensitive": EnumProviderFinishReason.CONTENT_FILTER,
    "error": EnumProviderFinishReason.ERROR,
    "network_error": EnumProviderFinishReason.ERROR,
    "tool_calls": EnumProviderFinishReason.TOOL_CALLS,
    "function_call": EnumProviderFinishReason.FUNCTION_CALL,
    "absent": EnumProviderFinishReason.ABSENT,
}

#: What is said of an answer that the provider's own filter stopped.
REFUSED_BY_PROVIDER_MESSAGE = (
    "The provider refused to finish this answer: finish_reason=content_filter"
)

#: What is said of an answer that broke off with an error and no words about it.
BROKEN_OFF_MESSAGE = "The provider broke off its answer with an error: unavailable"

__all__ = [
    "BROKEN_OFF_MESSAGE",
    "END_WORDS",
    "REFUSED_BY_PROVIDER_MESSAGE",
    "EnumProviderFinishReason",
]
