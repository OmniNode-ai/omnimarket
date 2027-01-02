# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC11: a cut or failed answer is never given as finished.

What can go wrong, written down before the code:

1. The provider fails half way and marks it inside the choice, as OpenRouter's page
   shows, and the user gets half a text as the answer.
2. The provider uses an end word that we do not know as bad: Z.AI's ``network_error``,
   ``sensitive`` and ``model_context_window_exceeded``, OpenRouter's ``error``.
3. The same answer passes in the cloud and fails on the user's computer.
4. An answer that a filter stopped is called cut, or a cut one is called refused, and
   the user is told to do the wrong thing.
5. A good answer is refused, or an unknown word now ends a task that works today.
6. An unknown word is thrown away, so nobody sees that a provider has a new one.
7. Claude refuses before its first word, so its answer has no text. The user reads that
   the answer is broken, and the tokens are lost.
8. A failure inside the choice, or an unknown word, repeats the key.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_request import (
    ModelLlmDelegationCallRequest,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from tests.unit.delegation.provider_stand_in import (
    KEY,
    TASK,
    StandIn,
    chat_answer,
    claude_answer,
    every_provider_is_here,
    from_the_cloud,
    from_this_computer,
    row_url,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

RECEIPT = (
    Path(__file__).parents[2]
    / "fixtures/receipts/provider_request_fields_2026_12_30.json"
)
SENT = json.loads(RECEIPT.read_text(encoding="utf-8"))["requests_before"]["requests"]
GLM = next(sent["model"] for sent in SENT if sent["provider"] == "glm")
CLAUDE = next(sent["model"] for sent in SENT if sent["provider"] == "anthropic")
FAILED = {
    "code": 502,
    "message": "Provider disconnected mid-stream",
    "metadata": {"error_type": "provider_unavailable"},
}

both_places = pytest.mark.parametrize("place", ["cloud", "computer"])


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    with every_provider_is_here(monkeypatch) as here:
        yield here


async def _answer(
    place: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    asked: tuple[str, str] = ("glm", GLM),
) -> tuple[bool, str]:
    """Whether the task counts as done, and all that the caller gets back."""
    if place == "cloud":
        said = from_the_cloud(*asked)
        return not said.error_message, said.model_dump_json()
    got = await from_this_computer(monkeypatch, tmp_path, *asked)
    return got.status == "completed", got.model_dump_json()


@both_places
@pytest.mark.parametrize(
    ("choice", "meaning"),
    [
        ({"finish_reason": "error", "error": FAILED}, "disconnected mid-stream"),
        ({"finish_reason": "stop", "error": FAILED}, "disconnected mid-stream"),
        ({"finish_reason": "stop", "error": {"code": 502}}, "model_unavailable"),
        ({"finish_reason": "stop", "error": "it broke"}, "model_unavailable"),
        ({"finish_reason": "error"}, "model_unavailable"),
        ({"finish_reason": "network_error"}, "model_unavailable"),
        ({"finish_reason": "model_context_window_exceeded"}, "finish_reason=length"),
        ({"finish_reason": "sensitive"}, "content_filter"),
        ({"finish_reason": " SENSITIVE "}, "content_filter"),
        ({"finish_reason": "content_filter"}, "content_filter"),
    ],
)
async def test_half_an_answer_is_a_failure_and_says_why(
    place: str,
    choice: dict[str, Any],
    meaning: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stand_in.says = (200, chat_answer(GLM, **choice))

    done, said = await _answer(place, monkeypatch, tmp_path)

    assert not done, "half an answer was given as finished"
    assert meaning in said


@both_places
@pytest.mark.parametrize(
    ("word", "meaning"),
    [
        ("refusal", "content_filter"),
        ("model_context_window_exceeded", "finish_reason=length"),
        ("max_tokens", "finish_reason=length"),
    ],
)
@pytest.mark.parametrize("content", [[{"type": "text", "text": "Half a"}], []])
async def test_half_an_answer_of_claude_is_a_failure_too(
    place: str,
    content: list[dict[str, str]],
    word: str,
    meaning: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stand_in.says = (200, claude_answer(CLAUDE, stop_reason=word, content=content))

    done, said = await _answer(place, monkeypatch, tmp_path, ("anthropic", CLAUDE))

    assert not done, "half an answer was given as finished"
    assert meaning in said


def _one_call(
    model: str, provider: str, protocol: str = "openai_chat"
) -> ModelLlmDelegationCallResult:
    """One call of the step that runs on the user's own computer."""
    result = HandlerLlmDelegationCall().handle(
        ModelLlmDelegationCallRequest(
            request_id="omn-26688",
            correlation_id="omn-26688",
            causation_id="omn-26688",
            endpoint_ref=row_url(provider),
            provider=provider,
            inference_protocol=protocol,
            model_id=model,
            prompt=TASK,
            prompt_hash="",
            timeout_seconds=30.0,
            max_tokens=64,
            temperature=1.0,
        )
    )
    assert isinstance(result, ModelLlmDelegationCallResult)
    return result


@pytest.mark.parametrize("content", [[{"type": "text", "text": "Half a"}], []])
def test_a_refusal_of_claude_on_this_computer_keeps_its_tokens_and_no_text(
    content: list[dict[str, str]], stand_in: StandIn
) -> None:
    says = claude_answer(CLAUDE, stop_reason="refusal", content=content)
    stand_in.says = (200, says)

    result = _one_call(CLAUDE, "anthropic", "anthropic_messages")

    assert not result.success
    assert "refused" in (result.error_message or "")
    assert (result.tokens_in, result.tokens_out) == (9, 7)
    assert not result.content
    assert result.raw_response is None


@pytest.mark.parametrize("word", ["end_turn", None])
def test_an_empty_answer_of_claude_without_a_reason_stays_an_error(
    word: str | None, stand_in: StandIn
) -> None:
    stand_in.says = (200, claude_answer(CLAUDE, stop_reason=word, content=[]))

    result = _one_call(CLAUDE, "anthropic", "anthropic_messages")

    assert not result.success
    assert result.error_message == "API returned empty content array"


def test_a_refused_answer_keeps_its_tokens(stand_in: StandIn) -> None:
    stand_in.says = (200, chat_answer(GLM, finish_reason="sensitive"))

    said = from_the_cloud("glm", GLM)

    assert (said.prompt_tokens, said.completion_tokens) == (9, 5)


@both_places
@pytest.mark.parametrize("word", ["stop", "tool_calls", "eos_token", None])
async def test_a_finished_answer_and_an_unknown_word_pass_as_before(
    place: str,
    word: str | None,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stand_in.says = (200, chat_answer(GLM, finish_reason=word, error=None))

    done, said = await _answer(place, monkeypatch, tmp_path)

    assert done, said
    assert "The sea is wide." in said


@both_places
async def test_an_unknown_word_is_written_down(
    place: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    for asked, answer in (
        (("glm", GLM), chat_answer(GLM, finish_reason="eos_token")),
        (("anthropic", CLAUDE), claude_answer(CLAUDE, stop_reason="eos_token")),
    ):
        caplog.clear()
        stand_in.says = (200, answer)

        _done, said = await _answer(place, monkeypatch, tmp_path, asked)

        assert "eos_token" in caplog.text
        assert place == "computer" or "eos_token" in said


@both_places
@pytest.mark.parametrize("before", ["ended ", "x" * 55])
async def test_an_unknown_word_never_repeats_the_key(
    place: str,
    before: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    stand_in.says = (200, chat_answer(GLM, finish_reason=f"{before}{KEY}"))

    done, said = await _answer(place, monkeypatch, tmp_path)

    assert done, said
    assert "unknown end word" in caplog.text
    assert "(it held a key)" in caplog.text
    # Nor a piece of it, where the word is cut to its first 64 letters.
    assert KEY[:6] not in said + caplog.text


@both_places
@pytest.mark.parametrize(
    "word",
    [
        "ended Bearer " + "never-sent-" + "WxYz",
        "ended " + "sk-" + "proj****" + "WxYz",
        "ended " + "sk-" + "proj\u2026" + "WxYz",
    ],
    ids=["a token", "a masked key", "a masked key, one sign"],
)
async def test_a_key_that_was_not_sent_is_not_written_down_either(
    place: str,
    word: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    stand_in.says = (200, chat_answer(GLM, finish_reason=word))

    done, said = await _answer(place, monkeypatch, tmp_path)

    assert done, said
    assert "(it held a key)" in caplog.text
    assert "WxYz" not in said + caplog.text


@both_places
async def test_an_empty_end_word_is_not_called_a_key(
    place: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    stand_in.says = (200, chat_answer(GLM, finish_reason=""))

    done, said = await _answer(place, monkeypatch, tmp_path)

    assert done, said
    assert "held a key" not in caplog.text


@both_places
async def test_an_error_beside_the_text_of_claude_is_a_failure(
    place: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    error = {"type": "overloaded_error", "message": "Overloaded for now"}
    stand_in.says = (200, claude_answer(CLAUDE, error=error))

    done, said = await _answer(place, monkeypatch, tmp_path, ("anthropic", CLAUDE))

    assert not done, "half an answer was given as finished"
    assert "Overloaded for now" in said


@both_places
async def test_a_failure_in_the_choice_never_repeats_the_key(
    place: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    error = {"code": 502, "message": f"upstream refused {KEY}"}
    stand_in.says = (200, chat_answer(GLM, finish_reason="error", error=error))

    done, said = await _answer(place, monkeypatch, tmp_path)

    assert not done
    assert "upstream refused" in said
    assert KEY not in said
