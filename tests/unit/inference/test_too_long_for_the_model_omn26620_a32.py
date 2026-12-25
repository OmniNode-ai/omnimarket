# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A server that says a task is too long for its model is understood (OMN-26620 AC208).

A server answered 400 "maximum context length is 8192 tokens" to a long text. onex said that
the server did not respond, and marked its model Not working.

Failure modes, listed before the code:

L1  the words of a server are not known, so its refusal counts as a server that is not there
L2  another refusal counts as too long, and the person shortens a task for nothing
L3  the answer that was asked for has no room, and a short task is called too long
"""

from __future__ import annotations

import json

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.inference.provider_response_error import (
    failure_class_for_status,
    provider_error_from_body,
)

pytestmark = pytest.mark.unit


def _said(message: str, **more: object) -> str:
    return json.dumps({"error": {"message": message, **more}})


@pytest.mark.parametrize(
    ("status", "body"),
    [
        pytest.param(
            400,
            _said(
                "This model's maximum context length is 512 tokens. However, your "
                "prompt contains at least 513 input tokens.",
                type="BadRequestError",
                code=400,
            ),
            id="vLLM",
        ),
        pytest.param(
            400,
            _said(
                "request (71000 tokens) exceeds the available context size (8192 "
                "tokens), try increasing it",
                type="exceed_context_size_error",
                code=400,
            ),
            id="llama.cpp",
        ),
        pytest.param(
            400,
            json.dumps(
                {
                    "error": "The number of tokens to keep from the initial prompt is "
                    "greater than the context length."
                }
            ),
            id="LM Studio",
        ),
        pytest.param(
            400,
            _said(
                "input length (1288967 tokens) exceeds the model's maximum context "
                "length (262144 tokens)",
                type="invalid_request_error",
                code=None,
            ),
            id="Ollama",
        ),
        pytest.param(
            400,
            _said("Too many tokens.", code="context_length_exceeded"),
            id="OpenAI, by its code",
        ),
        pytest.param(
            400,
            _said(
                "This endpoint's maximum context length is 131072 tokens. However, you "
                "requested about 135349 tokens (60662 of text input, 10687 of tool "
                "input, 64000 in the output). Please reduce the length of either one."
            ),
            id="OpenRouter",
        ),
        pytest.param(
            400,
            _said(
                "The input token count (1300000) exceeds the maximum number of tokens "
                "allowed (1048576).",
                code=400,
                status="INVALID_ARGUMENT",
            ),
            id="Google",
        ),
        pytest.param(
            400,
            _said(
                "prompt is too long: 215400 tokens > 200000 maximum",
                type="invalid_request_error",
            ),
            id="Anthropic",
        ),
        pytest.param(400, _said("Prompt too long", code="1261"), id="Z.AI"),
        pytest.param(
            413, "<h1>413 Request Entity Too Large</h1>", id="a server before it"
        ),
    ],
)
def test_ac208_a_server_that_says_too_long_is_understood(
    status: int, body: str
) -> None:
    """L1."""
    found = failure_class_for_status(status, body)
    assert found is EnumDelegationFailureClass.CONTEXT_TOO_LARGE


def test_ac208_a_server_that_says_so_in_an_answer_is_understood() -> None:
    """L1: a server that has begun its answer has no status left to refuse with."""
    words = "The number of tokens to keep from the initial prompt is greater than the "
    error = provider_error_from_body({"error": {"message": words + "context length."}})
    assert error is not None
    assert error.failure_class is EnumDelegationFailureClass.CONTEXT_TOO_LARGE


@pytest.mark.parametrize(
    ("status", "body", "meant"),
    [
        (400, _said("this model does not support tools"), None),
        (400, _said("max_tokens is too large: 100000. At most 16384 are given."), None),
        (404, _said("no model of that name"), "provider_model_not_found"),
        (
            429,
            _said(
                "Request too large on tokens per min (TPM): Limit 30000, Requested "
                "71000.",
                code="rate_limit_exceeded",
            ),
            "rate_limited",
        ),
        (503, _said("the model is loading"), None),
        (400, "", None),
    ],
)
def test_ac208_another_refusal_is_not_too_long(
    status: int, body: str, meant: str | None
) -> None:
    """L2."""
    found = failure_class_for_status(status, body)
    assert (found.value if found else None) == meant


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(
            "This model's maximum context length is 8192 tokens. However, you requested "
            "8192 output tokens and your prompt contains at least 400 input tokens, for a "
            "total of at least 8592 tokens.",
            id="no room for the output",
        ),
        pytest.param(
            "This model's maximum context length is 8192 tokens. However, you requested "
            "8592 tokens (400 in the messages, 8192 in the completion).",
            id="no room for the completion",
        ),
        pytest.param(
            "'max_tokens' is too large: 8192. This model's maximum context length is 8192 "
            "tokens and your request has 400 input tokens.",
            id="max_tokens is too large",
        ),
    ],
)
def test_ac208_a_model_without_room_for_an_answer_does_not_blame_the_task(
    message: str,
) -> None:
    """L3: every task is refused, however short it is."""
    assert failure_class_for_status(400, _said(message)) is None
