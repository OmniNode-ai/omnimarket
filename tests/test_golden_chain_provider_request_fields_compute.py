# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC8: the rules for the request fields, reached as the node's contract names them.

The whole way of a request is in ``test_provider_request_fields_omn26688``. Here is what
that way cannot show: every model of the recorded pages, the edges of the rules, and
that a broken rule is refused.
"""

from __future__ import annotations

import json
from importlib import import_module
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.models.delegation.model_provider_request_fields import (
    ModelRequestFieldRules,
)
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    _NEAR_NAME_SUFFIXES,
)
from omnimarket.nodes.node_provider_request_fields_compute.container.container_provider_request_fields import (
    PROVIDER_REQUEST_FIELDS,
)
from omnimarket.nodes.node_provider_request_fields_compute.protocols.protocol_provider_request_fields import (
    ProtocolProviderRequestFields,
)

pytestmark = pytest.mark.unit

NODE = "omnimarket.nodes.node_provider_request_fields_compute"
OTHER = "https://models.example.com/v1/chat/completions"
SAMPLING = {"temperature": 0.3, "top_p": 0.9}
OFF = {"chat_template_kwargs": {"enable_thinking": False}}
PAGES = json.loads(
    (
        Path(__file__).parent
        / "fixtures/receipts/provider_request_fields_2026_12_30.json"
    ).read_text(encoding="utf-8")
)
OPENAI_MODELS = PAGES["openai"]["models"]
#: What OpenAI's page says of a model that takes a temperature.
FREE = {"default effort none", "does not reason"}
THINKS = next(m for m, says in OPENAI_MODELS.items() if says not in FREE)


def _url(provider: str) -> str:
    row = resolve_byok_provider_backend(provider)
    assert row is not None
    return row.endpoint_url


def _contract() -> dict[str, Any]:
    contract = yaml.safe_load(files(NODE).joinpath("contract.yaml").read_text())
    assert isinstance(contract, dict)
    return contract


def _named(path: str) -> Any:
    module, name = path.rsplit(".", 1)
    return getattr(import_module(module), name)


def _sent(
    url: str, model: str, fields: dict[str, Any], provider: str | None = None
) -> dict[str, Any]:
    declared = _contract()["handler"]
    handler = getattr(import_module(declared["module"]), declared["class"])()
    result = handler.handle(
        _named(declared["input_model"])(
            endpoint_url=url, model_id=model, provider=provider, fields=fields
        )
    )
    assert isinstance(result, _named(declared["output_model"]))
    kept = result.fields
    assert isinstance(kept, dict)
    return kept


def test_the_container_gives_the_handler_of_the_contract() -> None:
    assert isinstance(PROVIDER_REQUEST_FIELDS, ProtocolProviderRequestFields)
    assert type(PROVIDER_REQUEST_FIELDS).__name__ == _contract()["handler"]["class"]


@pytest.mark.parametrize("provider", ["openai", "opencode", "opencode-go"])
def test_every_model_gets_what_its_pages_say(provider: str) -> None:
    models = PAGES[provider]["models"]
    assert len(models) > 30, "the receipt lost its models"
    for model in models:
        refused = set() if provider == "openai" else set(models[model])
        if OPENAI_MODELS.get(model, "does not reason") not in FREE:
            refused = set(SAMPLING)

        sent = _sent(_url(provider), model, SAMPLING)

        assert set(sent) == set(SAMPLING) - refused, model


def test_a_rule_reaches_the_whole_name_and_no_other() -> None:
    url = _url("openai")
    for refusing in (THINKS, THINKS.upper(), f"{THINKS}-2026-04-23"):
        assert _sent(url, refusing, SAMPLING) == {}, refusing
    for other in (f"my-{THINKS}", f"{THINKS}-chat-latest", "model-a"):
        assert _sent(url, other, SAMPLING) == SAMPLING, other


def test_every_name_that_setup_calls_near_is_an_own_server() -> None:
    """The rule has its own list, because a handler may not import another one."""
    assert set(_NEAR_NAME_SUFFIXES) >= {".ts.net"}
    for ending in _NEAR_NAME_SUFFIXES:
        assert _sent(f"http://gpu{ending}:8000/v1", "model-a", OFF) == OFF, ending


def test_the_rules_leave_the_limit_of_the_answer() -> None:
    limits = {"max_tokens": 64, "max_completion_tokens": 64}
    for provider in ("openai", "opencode", "opencode-go"):
        for model in PAGES[provider]["models"]:
            sent = _sent(_url(provider), model, SAMPLING | limits)
            assert limits.items() <= sent.items(), model


def test_a_glm_that_must_think_is_never_told_to_stop() -> None:
    off, on = ({"thinking": {"type": kind}} for kind in ("disabled", "enabled"))
    for url in (_url("glm"), _url("opencode"), OTHER):
        for bare in PAGES["glm"]["thinking_can_only_be_enabled"]:
            for model in (bare, f"z-ai/{bare}", f"a/b/{bare.upper()}", f"{bare}:free"):
                assert _sent(url, model, off) == {}, model
                assert _sent(url, model, on) == on, model
        for model in PAGES["glm"]["thinking_can_be_disabled"]:
            assert _sent(url, model, off) == off, model


def test_the_address_names_the_provider_before_the_row_does() -> None:
    assert _sent(_url("openai"), THINKS, SAMPLING, provider="local") == {}
    assert _sent(_url("openai"), "model-a", OFF, provider="vllm") == {}


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("http://localhost:8000/v1/chat/completions", True),
        ("http://gpu.lan:8000/v1/chat/completions", True),
        ("http://[::1]:8000/v1/chat/completions", True),
        ("http://GPU.HOME.arpa:8000/v1/chat/completions", True),
        ("http://gpu.home.arpa:8000/v1/chat/completions", True),
        ("http://gpu.home:8000/v1/chat/completions", True),
        ("http://gpu.fritz.box:8000/v1/chat/completions", True),
        ("http://ts.net.example.com/v1/chat/completions", False),
        ("http://myhome.example.com/v1/chat/completions", False),
        ("http://notfritz.box/v1/chat/completions", False),
        ("http://8.8.8.8:8000/v1/chat/completions", False),
        ("http://localhost.example.com/v1/chat/completions", False),
        ("not an address", False),
    ],
)
def test_an_own_server_is_known_by_its_address(url: str, kept: bool) -> None:
    assert _sent(url, "model-a", OFF) == (OFF if kept else {})


def test_our_line_goes_once_and_only_with_the_switch() -> None:
    task = {"role": "user", "content": "/no_think\n/no_think\nSay hello."}
    first = {"role": "system", "content": "/no_think\nBe kind."}
    body = {"messages": [first, task]}

    assert _sent(OTHER, "model-a", body) == body
    assert _sent(OTHER, "model-a", body | OFF) == {
        "messages": [first, {"role": "user", "content": "/no_think\nSay hello."}]
    }
    assert task["content"] == "/no_think\n/no_think\nSay hello.", "the input changed"


@pytest.mark.parametrize("messages", [None, [], [{"role": "user", "content": [1]}]])
def test_a_body_of_another_shape_is_not_broken(messages: Any) -> None:
    assert _sent(OTHER, "m", {"messages": messages} | OFF) == {"messages": messages}


def test_a_rule_without_its_page_is_refused() -> None:
    rule = {"fields": ["top_p"], "providers": ["openai"], "models": ["m"]}
    with pytest.raises(ValidationError, match="page"):
        ModelRequestFieldRules.model_validate(
            {"leave_out": [rule], "cannot_stop_thinking": [], "only_to": []}
        )


def test_the_node_has_no_topic() -> None:
    contract = _contract()
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    assert "handler_routing" not in contract
