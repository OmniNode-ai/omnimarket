# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688: a change for one provider reaches no other of the ten.

What can go wrong, written down before the test:

1. A rule for one provider is written so wide that it changes another's request.
2. Shared code takes one provider for another by its address, its name or its answer.
3. A header that one provider asks for goes to another one.
4. A new provider is offered and nobody records what it is sent.
5. The user's computer changes and the cloud does not, or the other way round.

One task goes through the real call step to a server on this machine, from the user's
computer and from the cloud. What was sent and how the answer was read is compared with
``fixtures/ten_providers/<provider>.json``, one file for each. A change for one provider may
change only its own file. A record names a case and no model; ``_model`` finds the model in
the receipt of 2026-12-30.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import handler_provider_request_fields
from omnimarket.handlers.routing.provider_client_headers import SESSION_HEADERS
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from tests.unit.delegation.provider_stand_in import (
    KEY,
    SAID,
    TASK,
    StandIn,
    every_provider_is_here,
    from_the_cloud,
    from_this_computer,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

RECORDS = Path(__file__).parents[2] / "fixtures/ten_providers"
EXPECTED: dict[str, dict[str, Any]] = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted(RECORDS.glob("*.json"))
}
RECEIPT = json.loads(
    (RECORDS.parent / "receipts/provider_request_fields_2026_12_30.json").read_text(
        encoding="utf-8"
    )
)
CASES = [
    pytest.param(provider, asked, place, id=f"{provider}-{asked['case']}-{place}")
    for provider, record in EXPECTED.items()
    for asked in record["requests"]
    for place in ("computer", "cloud")
]
#: The cases of each provider: a record that loses one turns red.
ASKED = {
    "anthropic": ["plain"],
    "gemini": ["plain", "opencode-list"],
    "glm": ["plain", "thinking-off", "only-thinking"],
    "local": ["plain", "with-vllm-switch"],
    "openai": ["not-thinking", "thinking", "opencode-list"],
    "openai_compatible": ["with-vllm-switch", "with-reasoning"],
    "opencode": ["with-vllm-switch", "thinking", "own-rule"],
    "opencode-go": ["no-rule", "thinking", "own-rule", "only-thinking"],
    "openrouter": ["with-vllm-switch", "with-reasoning"],
    "reflection": ["plain"],
}
#: Two rules about temperature for OpenAI's own models, which OpenCode serves too.
CHANGE_TOGETHER = [["openai", "opencode", "opencode-go"]] * 2
#: What the HTTP library adds to every request; it says nothing about a provider.
LIBRARY = {
    "accept",
    "accept-encoding",
    "connection",
    "content-length",
    "x-meant-for",
}


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    with every_provider_is_here(monkeypatch) as here:
        yield here


def _model(provider: str, case: str) -> str:
    """The first model of the receipt that is this case for this provider."""
    openai = RECEIPT["openai"]["models"]
    zen, go = RECEIPT["opencode"]["models"], RECEIPT["opencode-go"]["models"]
    family = "gpt" if provider == "openai" else "gemini"
    own, other = (go, zen) if provider == "opencode-go" else (zen, go)
    before = [
        (r["model"], r["fields"])
        for r in RECEIPT["requests_before"]["requests"]
        if r["provider"] == provider
    ]
    found = {
        # The list of OpenCode or of OpenCode Go names a field, and the other list does not.
        "own-rule": [m for m, no in own.items() if no and not other.get(m)],
        "no-rule": [m for m, no in own.items() if not no and m not in openai],
        # A model of OpenAI that thinks, and that both lists of OpenCode have.
        "thinking": [
            m for m in openai if "medium" in openai[m] and m in zen and m in go
        ],
        "not-thinking": [m for m, says in openai.items() if says == "does not reason"],
        # GLM is asked to stop thinking. One model can, the other is never told to.
        "thinking-off": RECEIPT["glm"]["thinking_can_be_disabled"],
        "only-thinking": [
            m
            for m in RECEIPT["glm"]["thinking_can_only_be_enabled"]
            if provider == "glm" or m in own
        ],
        # The provider's own model that OpenCode's list limits, and the provider does not.
        "opencode-list": [
            m
            for m, no in zen.items()
            if no and m not in openai and m.startswith(family)
        ],
        "with-vllm-switch": [m for m, sent in before if "chat_template_kwargs" in sent],
        "with-reasoning": [
            m
            for m, sent in before
            if "reasoning" in sent and "chat_template_kwargs" not in sent
        ],
        "plain": [m for m, sent in before if "chat_template_kwargs" not in sent],
    }[case]
    assert found, f"the receipt has no model for {provider}, {case}"
    return str(found[0])


def _headers(sent: dict[str, str]) -> dict[str, str]:
    """The headers without what is new in each run or each version."""
    kept = {k: v.replace(KEY, "<key>") for k, v in sent.items() if k not in LIBRARY}
    if kept.get("user-agent", "").startswith("onex"):
        kept["user-agent"] = "onex"
    elif "user-agent" in kept:
        kept["user-agent"] = "<library>"
    if kept.get("x-opencode-session", "").startswith("ses_"):
        kept["x-opencode-session"] = "ses_<conversation>"
    return kept


def _fields(body: dict[str, Any]) -> dict[str, Any]:
    """The fields; of the words only who says them, and whether our switch line is there."""
    kept = {k: v for k, v in body.items() if k not in ("messages", "system")}
    kept["messages"] = [message["role"] for message in body["messages"]]
    kept["system"] = "system" in body
    kept["no_think_line"] = "/no_think" in json.dumps(body["messages"])
    assert TASK in json.dumps(body["messages"]), "the task was not sent"
    return kept


async def _seen(
    provider: str,
    model: str,
    place: str,
    here: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> dict[str, Any]:
    """What one task sends from ``place`` to ``provider``, and what comes back."""
    url = EXPECTED[provider].get("own_address")
    if place == "cloud":
        got = from_the_cloud(provider, model, url=url)
        read = {
            "failed": bool(got.error_message),
            "text": SAID.split("\n")[1] in got.content,
            "model": got.model_used,
            "end": got.finish_reason,
            "tokens": [got.prompt_tokens, got.completion_tokens],
        }
    else:
        answer = await from_this_computer(
            monkeypatch, tmp_path, provider, model, url=url
        )
        read = {
            "failed": answer.status != "completed",
            "text": SAID.split("\n")[1] in answer.response,
            "model": answer.model_name,
            "end": answer.finish_reason,
            "tokens": [answer.metrics.input_tokens, answer.metrics.output_tokens],
        }
    assert len(here.bodies) == 1, "one task sends one request"
    seen = {
        "address": here.urls[0],
        "headers": _headers(here.headers[0]),
        "fields": _fields(here.bodies[0]),
        "read": read,
    }
    named: dict[str, Any] = json.loads(json.dumps(seen).replace(model, "<model>"))
    return named


def test_each_provider_that_onex_offers_has_its_own_record() -> None:
    assert set(EXPECTED) == {p.provider for p in setup_provider_traits().offered()}
    assert {
        provider: [asked["case"] for asked in record["requests"]]
        for provider, record in EXPECTED.items()
    } == ASKED


def test_the_rules_that_change_several_providers_are_these() -> None:
    """One line of such a rule changes the requests of all that it names. A new one is
    written down here first, so that nobody meets the others by surprise."""
    rules = handler_provider_request_fields._rules()
    named = [sorted(rule.providers) for rule in (*rules.leave_out, *rules.only_to)]

    assert [names for names in named if len(names) > 1] == CHANGE_TOGETHER
    # By the name of the model, for every provider: it is never told to stop thinking.
    assert len(rules.cannot_stop_thinking) == 1
    # By the address: the switches of vLLM, for each server on an own network.
    own_network = [r for r in rules.only_to if r.own_computer_or_network]
    assert [sorted(rule.providers) for rule in own_network] == [["vllm"]]
    # By the address: OpenCode and OpenCode Go get the same headers.
    assert set(SESSION_HEADERS) == {"opencode.ai"}


@pytest.mark.parametrize(("provider", "asked", "place"), CASES)
async def test_the_request_and_the_answer_are_those_of_the_provider(
    provider: str,
    asked: dict[str, Any],
    place: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    model = _model(provider, asked["case"])

    seen = await _seen(provider, model, place, stand_in, monkeypatch, tmp_path)

    assert seen == asked[place]
