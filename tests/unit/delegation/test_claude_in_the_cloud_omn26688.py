# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC10: a Claude task in the cloud is sent in Anthropic's format and read.

What can go wrong, written down before the code:

1. The task goes to the Messages API as a chat request, and every task is refused.
2. The key is sent as ``Authorization``, or as both headers, and a good key is refused.
3. The answer has no ``choices``, so a good answer is read as an empty one.
4. A cut or empty answer of Claude is given as finished.
5. The cloud builds another body than the user's own computer.
6. A wish for JSON is sent in OpenAI's field, which Anthropic refuses.
7. The chat address of Anthropic, or another provider, gets Anthropic's format too.
8. The workspace header of the route is lost on the way.
9. A refusal repeats the key, and the key reaches the record.
10. The instruction is sent in its new place, and the record says that it was not sent.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from tests.unit.delegation.provider_stand_in import (
    KEY,
    TASK,
    StandIn,
    claude_answer,
    every_provider_is_here,
    from_the_cloud,
    from_this_computer,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

RECEIPT = (
    Path(__file__).parents[2]
    / "fixtures/receipts/provider_request_fields_2026_12_30.json"
)
MODEL = next(
    sent["model"]
    for sent in json.loads(RECEIPT.read_text(encoding="utf-8"))["requests_before"][
        "requests"
    ]
    if sent["provider"] == "anthropic"
)
CHAT_ADDRESS = "https://api.anthropic.com/v1/chat/completions"


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    with every_provider_is_here(monkeypatch) as here:
        yield here


def test_the_request_is_a_messages_request(stand_in: StandIn) -> None:
    from_the_cloud("anthropic", MODEL)

    assert stand_in.urls == ["https://api.anthropic.com/v1/messages"]
    (headers,), (body,) = stand_in.headers, stand_in.bodies
    assert headers.get("x-api-key") == KEY
    assert headers.get("anthropic-version") == "2023-06-01"
    assert "authorization" not in headers
    assert set(body) == {"model", "max_tokens", "system", "messages"}
    assert [message["role"] for message in body["messages"]] == ["user"]
    assert TASK in str(body["messages"][0]["content"])


def test_the_limit_and_the_options_of_the_task_are_sent(stand_in: StandIn) -> None:
    options = {"stop_sequences": ["END"]}
    from_the_cloud(
        "anthropic", MODEL, max_tokens=1234, provider_request_options=options
    )

    (body,) = stand_in.bodies
    assert body["max_tokens"] == 1234
    assert body["stop_sequences"] == ["END"]


def test_tokens_from_the_cache_are_counted(stand_in: StandIn) -> None:
    usage = {
        "input_tokens": 3,
        "cache_creation_input_tokens": 5,
        "cache_read_input_tokens": 2,
        "output_tokens": 7,
    }
    stand_in.says = (200, claude_answer(MODEL, usage=usage))

    answer = from_the_cloud("anthropic", MODEL)

    assert (answer.prompt_tokens, answer.completion_tokens) == (10, 7)


def test_the_answer_is_read_with_its_model_and_its_tokens(stand_in: StandIn) -> None:
    answer = from_the_cloud("anthropic", MODEL)

    assert not answer.error_message
    assert "The sea is wide." in answer.content
    assert answer.model_used == MODEL
    assert answer.finish_reason == "stop"
    assert answer.llm_call_id == "msg_1"
    assert (answer.prompt_tokens, answer.completion_tokens) == (9, 7)


@pytest.mark.parametrize("sent", [True, False])
def test_the_record_says_whether_the_instruction_was_sent(
    sent: bool, stand_in: StandIn
) -> None:
    rule = "Answer with a table."
    answer = from_the_cloud(
        "anthropic",
        MODEL,
        system_prompt=f"Be brief. {rule}" if sent else "Be brief.",
        response_contract_instruction=rule,
        response_contract_sha256="0" * 64,
        response_contract_output_shape="markdown",
    )

    evidence = answer.response_contract_evidence
    assert evidence is not None
    assert evidence.conveyed is sent
    assert evidence.raw_response is not None
    assert evidence.raw_response.source_field == "content[].text"


@pytest.mark.parametrize(
    "changes",
    [
        {"stop_reason": "max_tokens"},
        {"content": []},
        {"content": [{"type": "text", "text": "  "}]},
    ],
)
def test_an_answer_that_is_cut_or_empty_is_a_failure(
    changes: dict[str, Any], stand_in: StandIn
) -> None:
    stand_in.says = (200, claude_answer(MODEL, **changes))

    answer = from_the_cloud("anthropic", MODEL)

    assert "x-api-key" in stand_in.headers[0], "it was not asked in Claude's format"
    assert answer.error_message
    assert not answer.content
    assert (answer.prompt_tokens, answer.completion_tokens) == (9, 7)


async def test_the_cloud_and_this_computer_send_the_same_fields(
    stand_in: StandIn, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from_the_cloud("anthropic", MODEL)
    await from_this_computer(monkeypatch, tmp_path, "anthropic", MODEL)

    assert set(stand_in.bodies[0]) == set(stand_in.bodies[-1])
    names = {"x-api-key", "anthropic-version", "authorization"}
    cloud, *_, computer = (
        {name: sent.get(name) for name in names} for sent in stand_in.headers
    )
    assert cloud == computer


@pytest.mark.parametrize("place", ["cloud", "computer"])
async def test_the_rules_for_chat_fields_never_touch_claudes_own_format(
    place: str, stand_in: StandIn, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A rule for a chat field would take a field that has another meaning here."""
    rules = Mock()
    rules.handle.side_effect = AssertionError("the rules were asked")
    steps = "omnimarket.nodes.node_llm_delegation_call_effect.handlers."
    for step in ("handler_inference_intent", "handler_llm_delegation_call"):
        monkeypatch.setattr(f"{steps}{step}.PROVIDER_REQUEST_FIELDS", rules)

    if place == "cloud":
        assert not from_the_cloud("anthropic", MODEL).error_message
    else:
        got = await from_this_computer(monkeypatch, tmp_path, "anthropic", MODEL)
        assert got.status == "completed"

    assert stand_in.urls[-1].endswith("/messages")
    rules.handle.assert_not_called()


def test_a_wish_that_claude_cannot_take_is_a_failure_and_not_sent(
    stand_in: StandIn,
) -> None:
    answer = from_the_cloud("anthropic", MODEL, response_format={"type": "json_schema"})

    assert "json_object only" in answer.error_message
    assert not stand_in.bodies


def test_a_wish_for_json_is_said_in_words(stand_in: StandIn) -> None:
    from_the_cloud("anthropic", MODEL, response_format={"type": "json_object"})

    (body,) = stand_in.bodies
    assert "response_format" not in body
    assert "one JSON object only" in body["system"]


@pytest.mark.parametrize(
    ("provider", "url"), [("anthropic", CHAT_ADDRESS), ("openai", None)]
)
def test_a_chat_address_keeps_the_chat_format(
    provider: str, url: str | None, stand_in: StandIn
) -> None:
    from_the_cloud(provider, MODEL, url=url)

    (headers,), (body,) = stand_in.headers, stand_in.bodies
    assert headers["authorization"] == f"Bearer {KEY}"
    assert "x-api-key" not in headers
    assert body["messages"][0]["role"] == "system"


def test_the_workspace_header_of_the_route_is_sent(stand_in: StandIn) -> None:
    from_the_cloud(
        "anthropic", MODEL, extra_headers={"anthropic-workspace-id": "wrkspc_test"}
    )

    (headers,) = stand_in.headers
    assert headers["anthropic-workspace-id"] == "wrkspc_test"
    assert headers.get("x-api-key") == KEY


@pytest.mark.parametrize("status", [401, 200])
def test_a_refusal_never_repeats_the_key(status: int, stand_in: StandIn) -> None:
    error = {"type": "authentication_error", "message": f"not a good one: {KEY}"}
    stand_in.says = (status, {"type": "error", "error": error})

    answer = from_the_cloud("anthropic", MODEL)

    assert stand_in.headers[0].get("x-api-key") == KEY
    assert "not a good one" in answer.error_message
    assert KEY not in answer.model_dump_json()
