# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC8: a request has only the fields that the provider's page allows.

What can go wrong, written down before the code:

1. A field that the model does not take is sent, and a good key gets a refusal.
2. The user's own computer and the cloud follow different rules.
3. The repair for one provider changes the request of another.
4. A rule reaches a model that does not need it: a model that takes ``temperature``
   loses it, or a model that can stop thinking no longer does.
5. A server on the user's own computer or network, or one of ours, loses the switch
   that turns thinking off, and answers get cut.
6. A field goes, but the text that came with it stays in the task.
7. The user typed the words that we cut, and their task is changed.
8. A pinned request is changed after its fingerprint was taken.
9. The user's own server has a name of a home network or a tailnet, and we take it for a
   remote one.
10. A model has its maker's name in front, and no rule knows it.
11. A temperature that the user chose goes away, and nothing says so.
12. The limit for the answer goes away with the temperature.

Each case is a real run of one task, see ``provider_stand_in``. The models come from
a dated receipt of the providers' own pages, which also holds what was sent before.
"""

from __future__ import annotations

import ipaddress
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.llm_cost_routing import (
    ModelLlmDelegationCompletedEvent,
)
from omnimarket.models.provider_payload_digest import provider_payload_sha256
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from tests.unit.delegation.provider_stand_in import (
    CUSTOM,
    TASK,
    StandIn,
    every_provider_is_here,
    from_the_cloud,
    from_this_computer,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

RECEIPT = json.loads(
    (
        Path(__file__).parents[2]
        / "fixtures/receipts/provider_request_fields_2026_12_30.json"
    ).read_text(encoding="utf-8")
)
BEFORE = RECEIPT["requests_before"]["requests"]
#: The range that is neither private nor public (RFC 6598). Overlay networks use it.
SHARED_RANGE = next(
    part
    for part in ipaddress.ip_network("100.0.0.0/8").subnets(new_prefix=10)
    if not part.is_private and not part.is_global
)
OWN_NETWORK = "http://gpu.lan:8000/v1/chat/completions"
OWN_OVERLAY = f"http://{SHARED_RANGE[9]}:8000/v1/chat/completions"
OWN_COMPUTER = "http://127.0.0.1:11434/v1/chat/completions"
#: Names that only a home network or a tailnet has.
OWN_NAMES = (".ts.net", ".home.arpa", ".home", ".fritz.box")
SWITCHES = {"chat_template_kwargs", "thinking_token_budget", "thinking_budget_tokens"}


def _before(**where: str) -> list[dict[str, Any]]:
    """The requests of the receipt that were sent from and to ``where``."""
    return [r for r in BEFORE if where.items() <= r.items()]


def _openai_says(*words: str) -> list[tuple[str, str]]:
    """The OpenAI models whose page says one of ``words``."""
    return [
        ("openai", m)
        for m, says in RECEIPT["openai"]["models"].items()
        if says in words
    ]


def _listed(provider: str, *, takes_it: bool) -> list[tuple[str, str]]:
    """Models of this provider's list that take a temperature, or do not."""
    return [
        (provider, model)
        for model, refused in RECEIPT[provider]["models"].items()
        if ("temperature" not in refused) is takes_it
    ]


THINKS = _openai_says("default effort medium", "none is refused", "no none offered")
NOT_NAMED = _openai_says("reasons, default effort not named")
FREE = _openai_says("default effort none", "does not reason")
#: The list says it takes a temperature, OpenAI's page says it thinks: either is enough.
ONLY_THE_MAKER = [
    ("opencode", model)
    for _, model in THINKS
    if RECEIPT["opencode"]["models"].get(model) == []
]
GLM_FORCED = RECEIPT["glm"]["thinking_can_only_be_enabled"]
#: A model of the user's own server and one of a remote server, both with a switch.
(OWN_MODEL, *_), (REMOTE_MODEL, *_) = (
    [r["model"] for r in _before(**where) if "chat_template_kwargs" in r["fields"]]
    for where in ({"address": "own server"}, {"address": "custom address"})
)


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    with every_provider_is_here(monkeypatch) as here:
        yield here


async def _sent(
    place: str,
    here: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
    model: str,
    *,
    backend_id: str = "chosen-rung",
    **how: Any,
) -> dict[str, Any]:
    """The first body that one task sends from ``place``."""
    if place == "cloud":
        from_the_cloud(provider, model, **how)
    else:
        await from_this_computer(
            monkeypatch, tmp_path, provider, model, backend_id=backend_id, **how
        )
    assert here.bodies, "nothing was sent"
    assert here.bodies[0]["model"] == model
    return here.bodies[0]


def _task_text(body: dict[str, Any]) -> str:
    return str(body["messages"][-1]["content"])


both_places = pytest.mark.parametrize("place", ["cloud", "computer"])


@both_places
@pytest.mark.parametrize(
    ("provider", "model"),
    [
        *THINKS[::4],
        *NOT_NAMED[::4],
        *ONLY_THE_MAKER[:1],
        *_listed("opencode", takes_it=False)[::15],
        *_listed("opencode-go", takes_it=False)[::5],
    ],
)
async def test_a_model_with_a_fixed_temperature_gets_none(
    place: str,
    provider: str,
    model: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(place, stand_in, monkeypatch, tmp_path, provider, model)

    assert not {"temperature", "top_p"} & set(body)
    assert {"max_tokens", "max_completion_tokens"} & set(body), "no limit is left"


@both_places
@pytest.mark.parametrize("taken", [True, False])
async def test_a_temperature_that_is_left_out_is_written_down(
    place: str,
    taken: bool,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    provider, model = FREE[0] if taken else THINKS[0]
    await _sent(place, stand_in, monkeypatch, tmp_path, provider, model)

    lines = [m for m in caplog.messages if m.startswith("temperature is left out")]
    assert len(lines) == (0 if taken else 1)
    assert all(model in line for line in lines)


@both_places
@pytest.mark.parametrize(
    ("provider", "model"),
    [*FREE[::9], *_listed("opencode-go", takes_it=True)[::9]],
)
async def test_a_model_that_takes_a_temperature_keeps_it(
    place: str,
    provider: str,
    model: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(place, stand_in, monkeypatch, tmp_path, provider, model)

    assert "temperature" in body


@both_places
@pytest.mark.parametrize(
    ("provider", "model", "can_stop"),
    [
        *(("glm", model, False) for model in GLM_FORCED),
        ("opencode-go", GLM_FORCED[0], False),
        *(("glm", m, True) for m in RECEIPT["glm"]["thinking_can_be_disabled"]),
    ],
)
async def test_glm_is_told_to_stop_thinking_only_when_it_can(
    place: str,
    provider: str,
    model: str,
    can_stop: bool,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(place, stand_in, monkeypatch, tmp_path, provider, model)

    assert (body.get("thinking") == {"type": "disabled"}) is can_stop


@both_places
@pytest.mark.parametrize(
    ("provider", "url"), [("openrouter", None), ("local", CUSTOM), ("glm", None)]
)
@pytest.mark.parametrize("maker", ["z-ai/", "zai-org/"])
async def test_glm_with_its_makers_name_is_never_told_to_stop(
    place: str,
    provider: str,
    url: str | None,
    maker: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    model = maker + GLM_FORCED[0].upper()
    body = await _sent(place, stand_in, monkeypatch, tmp_path, provider, model, url=url)

    assert body.get("thinking") != {"type": "disabled"}


@both_places
@pytest.mark.parametrize(
    "model", [GLM_FORCED[0], RECEIPT["glm"]["thinking_can_be_disabled"][0]]
)
async def test_openrouter_gets_no_thinking_field(
    place: str,
    model: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(
        place, stand_in, monkeypatch, tmp_path, "openrouter", f"z-ai/{model}"
    )

    assert "thinking" not in body
    assert "reasoning" in body


@both_places
@pytest.mark.parametrize(
    ("provider", "model", "url"),
    sorted(
        {
            (
                r["provider"],
                r["model"],
                CUSTOM if r["address"] == "custom address" else "",
            )
            for r in BEFORE
            if r["address"] != "own server"
            and ({"reasoning"} | SWITCHES) & set(r["fields"])
        }
    ),
)
@pytest.mark.parametrize("task_type", ["document", "reasoning"])
async def test_the_switches_of_one_server_do_not_reach_another(
    place: str,
    task_type: str,
    provider: str,
    model: str,
    url: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(
        place,
        stand_in,
        monkeypatch,
        tmp_path,
        provider,
        model,
        task_type=task_type,
        url=url or None,
    )

    assert not SWITCHES & set(body)
    assert ("reasoning" in body) is (provider == "openrouter")
    assert "/no_think" not in _task_text(body)


@both_places
@pytest.mark.parametrize(
    ("url", "backend_id"),
    [
        (OWN_NETWORK, "local-coder"),
        (OWN_NETWORK, "local-url"),
        (OWN_OVERLAY, "local-url"),
        (OWN_COMPUTER, "local-url"),
        *((f"http://gpu{n}:8000/v1/chat/completions", "local-url") for n in OWN_NAMES),
    ],
)
async def test_an_own_server_keeps_the_switch_without_any_mark(
    place: str,
    url: str,
    backend_id: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(
        place,
        stand_in,
        monkeypatch,
        tmp_path,
        "local",
        OWN_MODEL,
        url=url,
        backend_id=backend_id,
    )

    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert _task_text(body).startswith("/no_think\n")


@both_places
@pytest.mark.parametrize(("declared", "kept"), [("local", False), ("vllm", True)])
async def test_a_remote_server_gets_the_switch_only_when_marked_as_vllm(
    place: str,
    declared: str,
    kept: bool,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(
        place,
        stand_in,
        monkeypatch,
        tmp_path,
        declared,
        REMOTE_MODEL,
        url=CUSTOM,
        backend_id="local-url",
    )

    assert ("chat_template_kwargs" in body) is kept
    assert _task_text(body).startswith("/no_think\n") is kept


@both_places
async def test_words_that_the_user_typed_stay(
    place: str,
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body = await _sent(
        place,
        stand_in,
        monkeypatch,
        tmp_path,
        *THINKS[0],
        task=f"Explain what /no_think does.\n{TASK}",
    )

    assert "Explain what /no_think does." in _task_text(body)


def _call(**changes: Any) -> ModelLlmDelegationCallRequest:
    return ModelLlmDelegationCallRequest(
        **{
            "request_id": "omn-26688",
            "correlation_id": "omn-26688",
            "causation_id": "omn-26688",
            "endpoint_ref": CUSTOM,
            "model_id": REMOTE_MODEL,
            "prompt": TASK,
            "prompt_hash": "",
            "timeout_seconds": 30.0,
            "max_tokens": 64,
            "temperature": 0.3,
            "provider_request_options": {
                "chat_template_kwargs": {"enable_thinking": False}
            },
        }
        | changes
    )


def test_a_pinned_request_goes_out_as_it_was_pinned(
    stand_in: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        transport, "probe_served_models", lambda *_a, **_k: {REMOTE_MODEL}
    )
    pinned = {
        "model": REMOTE_MODEL,
        "messages": [{"role": "user", "content": TASK}],
        "max_tokens": 64,
        "temperature": 0.3,
        "chat_template_kwargs": {"enable_thinking": False},
    }

    result = HandlerLlmDelegationCall().handle(
        _call(expected_payload_sha256=provider_payload_sha256(pinned))
    )

    assert isinstance(result, ModelLlmDelegationCompletedEvent)
    assert result.success
    assert stand_in.bodies == [pinned]


@pytest.mark.parametrize(
    "before",
    [
        r
        for r in BEFORE
        if r["provider"] != "anthropic"
        and r["task_type"] == "document"
        # The requests that had to change are the cases above.
        and not SWITCHES & set(r["fields"])
        and r["address"] != "custom address"
    ],
    ids=lambda r: f"{r['provider']}-{r['model']}-{r['place']}",
)
async def test_the_other_providers_get_the_same_request_as_before(
    before: dict[str, Any],
    stand_in: StandIn,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    own = before["address"] == "own server"
    body = await _sent(
        before["place"],
        stand_in,
        monkeypatch,
        tmp_path,
        before["provider"],
        before["model"],
        url=OWN_NETWORK if own else None,
        backend_id="local-coder" if own else "chosen-rung",
    )

    fields = {k: v for k, v in body.items() if k not in ("model", "messages")}
    assert fields == before["fields"]
    assert TASK in _task_text(body)
    assert "/no_think" not in _task_text(body)


async def test_claude_from_this_computer_is_the_same_as_before(
    stand_in: StandIn, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (before,) = _before(provider="anthropic")
    body = await _sent(
        "computer", stand_in, monkeypatch, tmp_path, "anthropic", before["model"]
    )

    fields = {k: v for k, v in body.items() if k not in ("model", "messages", "system")}
    assert fields == before["fields"]
