# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex's ten providers, each set up under its own name with its own key (OMN-26688).

Every expected address, name and key below is written out here, not read from the
catalogue, so a wrong catalogue row fails too.

Failure modes, listed before the tests:
  T1  one provider's key or address overwrites another's
  T2  the names glm and zai split Z.AI into two providers
  T3  opencode and opencode-go, on one host, swap addresses or keys
  T4  openai_compatible loses the address the person typed
  T5  local is asked for a key, or one is stored for it
  T6  a call goes to another provider's address, or carries another's key
  T7  a name onex does not know falls back to some route
  T8  one provider's price is used for another's call, a provider's own price
      loses to models.dev, or an unknown price is shown as zero
  T9  a provider is named by its id, or by another name than its own docs use
  T10 a flat-rate subscription is offered with no ruling row
  T11 a provider outside the ten is asked for its key before it is refused

``onex setup`` with no ``--provider`` (it asks for one), and with ``--plan FILE``:
  T19 the question offers, or takes, a provider outside the ten
  T20 a refused name is asked again, so a piped key is read as the next name and printed;
      or a blank name passes, and the key is read as the name of a model
  T21 a plan names a provider outside the ten, alone or after one of the ten, and a key is
      read, from a pipe or at a terminal, for it or for the one before it
  T22 the setup saved by an older build holds one, and running it again reads its key, from
      a pipe or at a terminal; or it is refused with no way out, or only after the key of
      the provider being added was read; or a name that a person typed is blamed on it
  T23 the refusal goes too far: one of the ten is refused, by either of Z.AI's names;
      verify, which reads no key, is refused; or a saved provider whose key is kept keeps
      setup from going on with one of the ten

A request for JSON (``response_format``) on an Anthropic key:
  T12 the run stops before anything is sent
  T13 the OpenAI field is sent to Anthropic
  T14 the wish for JSON is dropped without a word
  T15 the caller's own system prompt is lost, or a call without one gets no sentence
  T16 it is accepted with message blocks or a tool, where the sentence has no place
  T17 a schema or another format is accepted and then ignored
  T18 a call that asks for no format changes, or another provider loses the field

Fakes only at the edges: the model lists, Z.AI's plan probe, the pinned test
delegation and the outbound call. The commands, the key store, the routes and the key lookup are real.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import Mock
from uuid import uuid4

import click
import pytest
import yaml
from click.testing import CliRunner
from pydantic import SecretStr, ValidationError

from omnimarket.cli.cli_secret import models_group
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers import model_catalog
from omnimarket.handlers.model_provider_labels import MODEL_LABELS
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.handlers.routing.byok_catalog_providers import (
    load_byok_catalog_plan_rulings,
)
from omnimarket.handlers.routing.byok_plan_detection import ModelByokPlanDetection
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_backend_provider,
    byok_model_price_with_source,
    load_byok_plan_catalog,
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.handlers.routing.local_byok_route import (
    registered_local_model_routes,
    resolve_pinned_byok_route,
)
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    registered_local_byok_providers,
)
from omnimarket.models.delegation.prompt_text_block import (
    ModelPromptMessage,
    ModelPromptTextBlock,
)
from omnimarket.models.priced_spend import priced_spend
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.anthropic_messages import (
    build_messages_payload,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SETUP = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
_MODEL = "fixture-model-1"
#: The address a person types for the hosted server of their own choice.
_TYPED = "https://models.example.com/v1"


class _Provider(NamedTuple):
    stored: str  #: the id its key is stored under
    typed: str  #: the name a person types
    label: str  #: the name its own docs use
    chat: str  #: where its calls go
    key: str


def _key(prefix: str, name: str) -> str:
    return f"{prefix}synthetic-omn26688-{name}-never-printed"


#: The nine with a key. The addresses are from each provider's own API docs.
KEYED = (
    _Provider(
        "gemini",
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        _key("AIza", "gemini"),
    ),
    _Provider(
        "openai",
        "openai",
        "OpenAI",
        "https://api.openai.com/v1/chat/completions",
        _key("sk-", "openai"),
    ),
    _Provider(
        "openrouter",
        "openrouter",
        "OpenRouter",
        "https://openrouter.ai/api/v1/chat/completions",
        _key("sk-or-", "openrouter"),
    ),
    _Provider(
        "reflection",
        "reflection",
        "Reflection AI",
        "https://api.reflection.ai/openai/v1/chat/completions",
        _key("", "reflection"),
    ),
    _Provider(
        "anthropic",
        "anthropic",
        "Anthropic",
        "https://api.anthropic.com/v1/messages",
        _key("sk-ant-", "anthropic"),
    ),
    _Provider(
        "glm",
        "zai",
        "Z.AI",
        "https://api.z.ai/api/paas/v4/chat/completions",
        _key("", "zai"),
    ),
    _Provider(
        "opencode",
        "opencode",
        "OpenCode",
        "https://opencode.ai/inference/openai/v1/chat/completions",
        _key("", "opencode"),
    ),
    _Provider(
        "opencode-go",
        "opencode-go",
        "OpenCode Go",
        "https://opencode.ai/inference/go/openai/v1/chat/completions",
        _key("", "opencode-go"),
    ),
    _Provider(
        "openai_compatible",
        "openai_compatible",
        "OpenAI-Compatible",
        "https://models.example.com/v1/chat/completions",
        _key("", "openai-compatible"),
    ),
)
#: The tenth takes an address and no key (spec decision 3, 2026-12-28).
LOCAL = ("local", "Local Provider")


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every store the commands write, under ``tmp_path``."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    folder = tmp_path / "state"
    folder.mkdir()
    db_path = folder / "delegation.sqlite"
    for module in (
        "omnimarket.inference.local_byok_credential_adapter",
        _SETUP,
    ):
        monkeypatch.setattr(f"{module}.default_evidence_db_path", lambda: db_path)
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(folder / "bifrost_overrides.yaml"))
    return folder


class _Lists:
    """Each provider's list-models endpoint: records the URL and headers it was sent."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.models = [_MODEL]

    def __call__(
        self, *, url: str, extra_headers: dict[str, str] | None = None, **_: Any
    ) -> Any:
        self.calls.append((url, json.dumps(extra_headers or {})))
        return {
            "data": [{"id": model, "object": "model"} for model in self.models],
            "models": [
                {
                    "name": f"models/{model}",
                    "supportedGenerationMethods": ["generateContent"],
                }
                for model in self.models
            ],
        }


@pytest.fixture
def lists(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: Path) -> _Lists:
    """The model lists and the pinned test delegation, both answered here."""
    found = _Lists()
    monkeypatch.setattr(byok_model_discovery, "get_models_json", found)
    runs: list[str] = []

    def endpoint(backend_id: str) -> str:
        overlay = state / "bifrost_overrides.yaml"
        rows = yaml.safe_load(overlay.read_text("utf-8")) if overlay.exists() else {}
        return next(
            (
                str(row["endpoint_url"])
                for row in rows.get("backends") or []
                if row["backend_id"] == backend_id
            ),
            "stub",
        )

    def pinned(backend_id: str, model: str | None = None) -> tuple[int, str, str]:
        runs.append(backend_id)
        receipt = tmp_path / f"run-{len(runs)}" / "receipt.json"
        receipt.parent.mkdir()
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": backend_id,
                    "model": model or found.models[0],
                    "endpoint": endpoint(backend_id),
                }
            ),
            encoding="utf-8",
        )
        return 0, "hello\n", f"receipt: {receipt}\n"

    monkeypatch.setattr(f"{_SETUP}.run_pinned_delegation", pinned)

    # Z.AI has two plans, and a new key is tried on both over the network.
    async def general(provider: str, _key: object, **_: object) -> Any:
        return ModelByokPlanDetection(
            provider=provider, plan="general_api", outcome="detected"
        )

    monkeypatch.setattr(
        "omnimarket.handlers.handler_model_keys.detect_byok_plan", general
    )
    return found


class _LocalServer(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps({"object": "list", "data": [{"id": _MODEL}]}).encode()
        self.send_response(200 if self.path == "/v1/models" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def local_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


class _KeyInput(io.BytesIO):
    """Standard input that records whether anything read it."""

    def __init__(self, text: str, *, terminal: bool = False) -> None:
        super().__init__(text.encode())
        self.asked = 0
        self._terminal = terminal

    def isatty(self) -> bool:
        return self._terminal

    def read(self, size: int | None = -1, /) -> bytes:
        # click tells a binary stream by reading zero bytes from it.
        self.asked += size != 0
        return super().read(size)

    def read1(self, size: int | None = -1, /) -> bytes:
        self.asked += size != 0
        return super().read1(size)


def _add_all_ten(local_server: str) -> None:
    """``onex models add`` for all ten, one after another, into one store."""
    runner = CliRunner()
    for one in KEYED:
        address = ("--url", _TYPED) if one.stored == "openai_compatible" else ()
        done = runner.invoke(
            models_group,
            ["add", one.typed, *address, "--model", _MODEL],
            input=f"{one.key}\n",
        )
        assert done.exit_code == 0, (one.typed, done.output, done.exception)
        assert one.key not in done.output, one.typed
    stdin = _KeyInput("a key nobody asked for\n")
    done = runner.invoke(
        models_group,
        ["add", LOCAL[0], "--url", local_server, "--model", _MODEL],
        input=stdin,
    )
    assert done.exit_code == 0, (done.output, done.exception)
    assert stdin.asked == 0, "Local Provider asked for a key"


def _stored(ref: str) -> str | None:
    return asyncio.run(LocalByokCredentialStore().get_secret(ref))


def _route(provider: str) -> ModelResolvedDelegationBackend:
    row = resolve_byok_provider_backend(provider)
    assert row is not None, provider
    route = resolve_pinned_byok_route(row.backend_id)
    assert route is not None, provider
    return route


# ------------------------------------------------------------------------- AC1


def test_ac1_all_ten_keep_their_own_key_and_address(
    lists: _Lists, local_server: str
) -> None:
    """T1-T5: checked after the tenth is added, so a later add that replaced an
    earlier one shows."""
    _add_all_ten(local_server)

    offered = {p.provider for p in setup_provider_traits().offered()}
    assert offered == {one.stored for one in KEYED} | {LOCAL[0]}
    for one in KEYED:
        assert _stored(f"llm.{one.stored}.api_key") == one.key, one.stored
        route = _route(one.stored)
        assert route.endpoint_ref == one.chat, one.stored
        assert route.model_id == _MODEL, one.stored
        assert route.secret_ref is not None
        assert _stored(route.secret_ref) == one.key, one.stored

    (local,) = registered_local_model_routes("research")
    assert local.endpoint_ref == f"{local_server}/v1/chat/completions"
    assert local.secret_ref is None
    registered = set(registered_local_byok_providers())
    assert {one.stored for one in KEYED} <= registered
    assert LOCAL[0] not in registered, "Local Provider has a stored key"
    assert "zai" not in registered, "Z.AI is a second provider beside glm"
    assert _stored("llm.zai.api_key") is None


def test_ac1_each_model_list_is_read_with_only_its_own_key(
    lists: _Lists, local_server: str
) -> None:
    """T1, T3: no provider's list request carries another provider's key."""
    _add_all_ten(local_server)

    for one in KEYED:
        hosts = {url.split("/")[2] for url, sent in lists.calls if one.key in sent}
        assert hosts == {one.chat.split("/")[2]}, one.stored
    for url, sent in lists.calls:
        assert sum(one.key in sent for one in KEYED) == 1, url
        if "opencode.ai" in url:
            go = "/inference/go/" in url
            assert (_key("", "opencode-go") in sent) is go, url


# ------------------------------------------------------------------------- AC2


class _Sent(NamedTuple):
    url: str
    headers: dict[str, str]
    payload: dict[str, Any]
    row: dict[str, Any]  #: what the run stored in delegation_events


#: Long enough to pass the research task's own quality gate, so one call is made.
_ANSWER = (
    "### ANSWER\nAccording to Smith (2020) and the theorem in section 3, the "
    "tradeoff is significant because the evidence shows X; therefore we conclude "
    "Y. See references [12] for the methodical analysis and the risk profile."
)


def _delegate(
    backend_id: str,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: list[tuple[str, dict[str, str], dict[str, Any]]] | None = None,
    tenant_id: str | None = "omninode",
    **over: Any,
) -> _Sent:
    """One delegation pinned to ``backend_id`` through the real local dispatch: it
    finds the route and the key itself, and stores the run. Only the outbound call is
    answered here. ``sent`` collects those calls for a run that raises; ``over`` is
    what the caller asks for besides the prompt."""
    sent = [] if sent is None else sent

    def post(
        *,
        endpoint_url: str,
        payload: dict[str, Any],
        extra_headers: dict[str, str],
        **_: Any,
    ) -> transport.ModelTransportResponse:
        sent.append((endpoint_url, dict(extra_headers), dict(payload)))
        native = endpoint_url.endswith("/v1/messages")
        body: dict[str, Any] = (
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": _ANSWER}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 11, "output_tokens": 22},
            }
            if native
            else {
                "choices": [{"message": {"content": _ANSWER}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 22},
            }
        )
        return transport.ModelTransportResponse(
            status_code=200, json_body={"model": payload["model"], **body}, latency_ms=1
        )

    monkeypatch.setattr(transport, "post_chat_completion", post)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
    monkeypatch.setattr(effect, "_get_served_model_ids", lambda _: None)
    monkeypatch.setattr(dispatch, "RunStepRecorder", Mock())
    records = state / "records.sqlite"
    correlation_id = uuid4()
    port = dispatch.LocalDelegationDispatchPort(
        effect_handler=effect.HandlerLlmDelegationCall(),
        evidence_db_path=records,
        effect_process_boundary=False,
    )
    monkeypatch.setattr(port, "_quota_snapshot", Mock(return_value=None))
    monkeypatch.setattr(port, "_deliver_quota_observation", Mock())
    receipt = asyncio.run(
        port.dispatch(
            prompt="Explain the tradeoff and cite the evidence.",
            task_type="research",
            correlation_id=correlation_id,
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=30,
            terminal_delivery_margin_seconds=5,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=tenant_id,
            backend_id=backend_id,
            **over,
        )
    )
    assert len(sent) == 1, receipt
    assert receipt["status"] == "completed", receipt
    with contextlib.closing(sqlite3.connect(records)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM delegation_events WHERE correlation_id = ?",
            (str(correlation_id),),
        ).fetchone()
    assert row is not None, "the run was not recorded"
    return _Sent(*sent[0], row=dict(row))


@pytest.mark.parametrize("one", KEYED, ids=lambda one: one.stored)
def test_ac2_delegation_posts_to_its_own_address_with_its_own_key(
    one: _Provider,
    lists: _Lists,
    local_server: str,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T3, T4, T6: all ten are set up, so another provider's key is there to be
    picked by mistake."""
    _add_all_ten(local_server)

    sent = _delegate(_route(one.stored).backend_id, state, monkeypatch)

    assert sent.url == one.chat
    carried = json.dumps(sent.headers)
    assert [p.stored for p in KEYED if p.key in carried] == [one.stored]
    if one.stored == "anthropic":
        # docs: the Messages API takes the key in x-api-key, with a version header.
        assert sent.headers.get("x-api-key") == one.key
        assert "anthropic-version" in sent.headers
    else:
        assert sent.headers["Authorization"] == f"Bearer {one.key}"
    if one.stored.startswith("opencode"):
        # the ruling row's page asks a client to name itself and its conversation
        assert sent.headers["User-Agent"].startswith("onex")
        assert sent.headers["x-opencode-session"].startswith("ses_")


def test_ac2_a_local_provider_is_called_at_its_address_with_no_key(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T5, T6: nine keys are stored and none goes to the keyless server."""
    _add_all_ten(local_server)
    (route,) = registered_local_model_routes("research")

    sent = _delegate(route.backend_id, state, monkeypatch)

    assert sent.url == f"{local_server}/v1/chat/completions"
    carried = json.dumps(sent.headers)
    assert not [p.stored for p in KEYED if p.key in carried]
    assert "Authorization" not in sent.headers


@pytest.mark.parametrize("name", ["not-a-provider", "opencode-pro", "openai-2", ""])
def test_ac2_a_name_onex_does_not_know_has_no_route(
    name: str,
    lists: _Lists,
    local_server: str,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T7: the ten resolve in the same store, so a None is not a broken lookup, and
    a run pinned to the name stops before any call."""
    _add_all_ten(local_server)
    for one in KEYED:
        assert _route(one.stored).endpoint_ref == one.chat

    assert resolve_byok_provider_backend(name) is None
    assert resolve_pinned_byok_route(f"byok-{name}") is None
    sent: list[tuple[str, dict[str, str], dict[str, Any]]] = []
    with pytest.raises(RuntimeError, match="No delegation backend"):
        _delegate(f"byok-{name}", state, monkeypatch, sent)
    assert sent == []


_JSON_OBJECT = {"type": "json_object"}
_JSON_SENTENCE = (
    "Answer with one JSON object only, with no other text and no code fence."
)
_JSON_SCHEMA = {
    "type": "json_schema",
    "json_schema": {"name": "result", "schema": {"type": "object"}},
}
_CALLER_RULE = "Caller rule: name every source you cite."


def _native_request(**over: Any) -> ModelLlmDelegationCallRequest:
    """A plain-prompt call on Anthropic's own protocol."""
    fields: dict[str, Any] = {
        "request_id": "r1",
        "correlation_id": "c1",
        "causation_id": "c1",
        "model_id": _MODEL,
        "endpoint_ref": "https://api.anthropic.com/v1/messages",
        "prompt": "List the sources.",
        "prompt_hash": "h",
        "task_type": "research",
        "timeout_seconds": 30.0,
        "model_tier": "cheap_cloud",
        "provider": "byok-anthropic-native",
        "inference_protocol": "anthropic_messages",
    }
    return ModelLlmDelegationCallRequest(**{**fields, **over})


def test_ac2_a_request_for_json_on_an_anthropic_key_is_sent_as_an_instruction(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T12-T15: Anthropic has no JSON mode without a schema and refuses the OpenAI
    field, so the wish goes into the system prompt, after the caller's own. The same
    run without the wish differs in that one sentence only."""
    _add_all_ten(local_server)
    backend_id = _route("anthropic").backend_id

    plain = _delegate(backend_id, state, monkeypatch, system_prompt=_CALLER_RULE)
    asked = _delegate(
        backend_id,
        state,
        monkeypatch,
        system_prompt=_CALLER_RULE,
        response_format=_JSON_OBJECT,
    )

    assert asked.url == "https://api.anthropic.com/v1/messages"
    assert "response_format" not in asked.payload
    assert _CALLER_RULE in plain.payload["system"]
    assert _JSON_SENTENCE not in json.dumps(plain.payload)
    assert asked.payload == {
        **plain.payload,
        "system": f"{plain.payload['system']}\n\n{_JSON_SENTENCE}",
    }


def test_ac2_a_request_for_json_on_an_openai_key_keeps_the_field(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T18: a provider with a JSON mode still gets the field, and no sentence."""
    _add_all_ten(local_server)

    sent = _delegate(
        _route("openai").backend_id, state, monkeypatch, response_format=_JSON_OBJECT
    )

    assert sent.payload["response_format"] == _JSON_OBJECT
    assert _JSON_SENTENCE not in json.dumps(sent.payload)


def test_ac2_a_request_for_json_with_no_system_prompt_still_says_so() -> None:
    """T15: the sentence is then the whole system prompt."""
    asked = build_messages_payload(_native_request(response_format=_JSON_OBJECT))
    plain = build_messages_payload(_native_request())

    assert "system" not in plain
    assert asked == {**plain, "system": _JSON_SENTENCE}


@pytest.mark.parametrize(
    "over",
    [
        {"response_format": _JSON_SCHEMA},
        {"response_format": {"type": "text"}},
        {"response_format": {**_JSON_OBJECT, "strict": True}},
        {
            "response_format": _JSON_OBJECT,
            "prompt": "",
            "messages": (
                ModelPromptMessage(
                    role="user", blocks=(ModelPromptTextBlock(text="List them."),)
                ),
            ),
        },
        {
            "response_format": _JSON_OBJECT,
            "tool_schema": {"name": "submit", "input_schema": {"type": "object"}},
        },
    ],
    ids=["schema", "text", "extra-field", "message-blocks", "tool"],
)
def test_ac2_a_format_anthropic_cannot_be_asked_for_is_refused(
    over: dict[str, Any],
) -> None:
    """T16, T17: refused by name, never accepted and then ignored. The same call
    without the format is accepted, so the refusal is about the format."""
    _native_request(**{k: v for k, v in over.items() if k != "response_format"})

    with pytest.raises(ValidationError, match="response_format"):
        _native_request(**over)


# ------------------------------------------------------------------------- AC3


def test_ac3_each_of_the_ten_has_the_name_its_own_docs_use() -> None:
    """T2, T9: the CLI and the TUI say the same name for each."""
    named = {one.stored: one.label for one in KEYED} | {LOCAL[0]: LOCAL[1]}
    for provider, label in named.items():
        assert MODEL_LABELS[provider] == label
        assert cli_tui._label(provider) == label
    assert {p.provider: p.label for p in setup_provider_traits().offered()} == named


def _index(prices: dict[tuple[str, str], float]) -> model_catalog.ModelsDevIndex:
    """A models.dev copy that states one price for each (provider, model)."""
    return model_catalog.ModelsDevIndex(
        models={
            (str(model_catalog.models_dev_provider_id(provider)), model): {
                "cost": {"input": price, "output": price}
            }
            for (provider, model), price in prices.items()
        },
        fetched_at="2026-12-28T06:00:00Z",
        stale=False,
        error=None,
    )


@pytest.mark.parametrize(
    ("provider", "own", "cost", "source"),
    [
        # Z.AI states $0.15 in and $0.50 out for its own model; models.dev says 9.
        ("glm", True, "0.00001265", "byok_provider_backends"),
        ("reflection", False, "0.0000132", "models.dev"),
        # The same model id, which models.dev prices for Reflection AI only.
        ("opencode", False, None, None),
    ],
    ids=["own-price", "models-dev", "unknown"],
)
def test_ac3_a_recorded_call_is_named_and_priced(
    provider: str,
    own: bool,
    cost: str | None,
    source: str | None,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T8: own price, else models.dev, else unknown and never zero. The call is a
    real dispatch of 11 tokens in and 22 out, read back from where it is stored."""
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    model = backend.model_prices[0].model_name if own else _MODEL
    index = _index({("glm", model): 9, ("reflection", _MODEL): 0.4})
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: index)
    lists.models = [model]
    (one,) = [p for p in KEYED if p.stored == provider]
    done = CliRunner().invoke(
        models_group, ["add", one.typed, "--model", model], input=f"{one.key}\n"
    )
    assert done.exit_code == 0, done.output

    row = _delegate(backend.backend_id, state, monkeypatch).row

    assert byok_backend_provider(row["backend_id"]) == provider
    assert row["model_name"] == model
    assert (row["tokens_input"], row["tokens_output"]) == (11, 22)
    priced = byok_model_price_with_source(
        row["backend_id"],
        backend.endpoint_url,
        model,
        models_dev_price=model_catalog.models_dev_price_with_read_time,
    )
    if cost is None:
        assert row["cost_usd"] is None, "an unknown price is stored as a number"
        assert priced is None
        assert priced_spend(row) is None
    else:
        assert Decimal(str(row["cost_usd"])) == Decimal(cost)
        assert priced is not None
        assert priced[1] == source
        assert priced_spend(row) == Decimal(cost)


# ------------------------------------------------------------------------- AC4


def test_ac4_every_offered_subscription_has_a_ruling_row() -> None:
    """T10: found by how the provider bills, not by a word in its name."""
    offered = {p.provider for p in setup_provider_traits().offered()}
    subscriptions = {
        row.provider
        for row in load_byok_plan_catalog().values()
        if row.provider in offered
        and row.customer_routable
        and row.limit_model.billing == "flat_rate_quota"
    }
    assert "opencode-go" in subscriptions, "the check no longer sees a subscription"

    rulings = {ruling.provider: ruling for ruling in load_byok_catalog_plan_rulings()}
    assert subscriptions <= set(rulings), "offered with no ruling row"
    go = rulings["opencode-go"]
    assert go.doc_url == "https://opencode.ai/docs/console/go"
    assert "other coding agents" in go.quote


# ------------------------------------------------------------------------- AC7


def _models_add(name: str, stdin: _KeyInput, home: Path) -> Any:
    return CliRunner().invoke(
        models_group, ["add", name, "--model", _MODEL], input=stdin
    )


def _setup(name: str, stdin: _KeyInput, home: Path) -> Any:
    from omnibase_core.cli.cli_commands import cli

    return CliRunner().invoke(
        cli,
        [
            *("setup", "--yes", "--no-interactive", "--component", "delegation"),
            *("--workspace", str(home / "ws"), "--provider", name, "--model", _MODEL),
        ],
        input=stdin,
        env={"HOME": str(home), "OMNIBASE_PATH": None, "ONEX_HOME": None},
    )


_COMMANDS = pytest.mark.parametrize(
    "command", [_models_add, _setup], ids=["models-add", "setup"]
)


@_COMMANDS
@pytest.mark.parametrize("name", ["deepseek", "hopscotch"], ids=["catalog", "retired"])
def test_ac7_a_provider_outside_the_ten_is_refused_before_its_key_is_read(
    command: Any, name: str, lists: _Lists, tmp_path: Path
) -> None:
    """T11: the key is on standard input, and nothing reads it."""
    stdin = _KeyInput(f"{_key('', 'outside')}\n")
    done = command(name, stdin, tmp_path / "home")

    assert done.exit_code != 0, done.output
    assert "is not a provider onex can" in " ".join(done.output.split())
    assert stdin.asked == 0, "the key was read before the refusal"
    assert lists.calls == []
    assert _stored(f"llm.{name}.api_key") is None


@_COMMANDS
def test_ac7_the_same_input_is_read_for_one_of_the_ten(
    command: Any, lists: _Lists, tmp_path: Path
) -> None:
    """The control for T11: an unread input above is a refusal, not a blind check."""
    stdin = _KeyInput(f"{KEYED[1].key}\n")
    command("openai", stdin, tmp_path / "home")
    assert stdin.asked > 0


@pytest.mark.parametrize("name", ["deepseek", "hopscotch"], ids=["catalog", "retired"])
def test_ac7_no_hidden_prompt_opens_at_a_terminal(
    name: str, lists: _Lists, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T11 at a terminal, where the key comes from a prompt and not from a pipe."""
    prompts: list[str] = []

    def getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return KEYED[1].key

    monkeypatch.setattr("omnimarket.cli.cli_secret.getpass", getpass)
    home = tmp_path / "home"
    done = _models_add(name, _KeyInput("", terminal=True), home)
    assert done.exit_code != 0, done.output
    assert prompts == []

    _models_add("openai", _KeyInput("", terminal=True), home)
    assert len(prompts) == 1, "the control: one of the ten does open the prompt"


class _LineInput(_KeyInput):
    """A pipe that hands over one line at a time, so what was not asked for stays in it."""

    def read(self, size: int | None = -1, /) -> bytes:
        return self.readline() if size else super().read(size)

    def read1(self, size: int | None = -1, /) -> bytes:
        return self.read(size)

    def left(self) -> str:
        return self.getvalue()[self.tell() :].decode()


class _SetupRun(NamedTuple):
    done: Any
    catalog: list[tuple[str, str | None]]
    applied: list[tuple[str, ...]]

    @property
    def said(self) -> str:
        return " ".join(self.done.output.split())


@pytest.fixture
def setup_run(
    lists: _Lists, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[..., _SetupRun]:
    """``onex setup`` up to the first call that would leave it: the model list of a
    provider (recorded, refused), or the workflow that installs (recorded, stopped)."""
    from omnibase_core.cli.cli_commands import cli

    from omnimarket.nodes.node_onex_setup_effect import cli as setup_cli
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_workflow import (
        HandlerSetupWorkflow,
    )

    catalog: list[tuple[str, str | None]] = []
    applied: list[tuple[str, ...]] = []

    def discover(*, url: str, key: Any = None, **_: Any) -> Any:
        catalog.append((url, key.get_secret_value() if key else None))
        raise OSError("no network in this test")

    def handle(self: Any, plan: Any) -> Any:
        applied.append(tuple(one.provider for one in plan.providers))
        raise click.ClickException("stopped by the test before anything is installed")

    monkeypatch.setattr(setup_cli, "discover_models", discover)
    monkeypatch.setattr(HandlerSetupWorkflow, "handle", handle)

    def run(stdin: _KeyInput, *args: str) -> _SetupRun:
        done = CliRunner().invoke(
            cli,
            ["setup", *args],
            input=stdin,
            env={
                "HOME": str(tmp_path / "home"),
                "OMNIBASE_PATH": None,
                "ONEX_HOME": None,
            },
        )
        return _SetupRun(done, catalog, applied)

    return run


_ASKING = ("--interactive", "--component", "delegation", "--workspace")
_REFUSED = "is not a provider onex can set up. Nothing was saved."


@pytest.mark.parametrize(
    ("name", "shown"),
    [("deepseek", "deepseek"), ("hopscotch", "hopscotch"), (" ", "a blank name")],
    ids=["catalog", "retired", "blank"],
)
def test_ac7_setup_that_asks_for_the_provider_refuses_one_outside_the_ten(
    name: str, shown: str, setup_run: Callable[..., _SetupRun], tmp_path: Path
) -> None:
    """T19 and T20."""
    secret = _key("", "outside")
    stdin = _LineInput(f"{name}\n{secret}\n")
    run = setup_run(stdin, *_ASKING, str(tmp_path / "ws"))

    assert run.done.exit_code != 0, run.said
    assert f"{shown} {_REFUSED}" in run.said
    assert stdin.left() == f"{secret}\n", "the key was read"
    assert secret not in run.said
    assert (run.catalog, run.applied) == ([], [])
    assert _stored(f"llm.{name}.api_key") is None


def test_ac7_setup_that_asks_for_the_provider_offers_the_ten(
    setup_run: Callable[..., _SetupRun], tmp_path: Path
) -> None:
    """T19: read from the question itself."""
    run = setup_run(_LineInput(""), *_ASKING, str(tmp_path / "ws"))
    asked = re.search(r"Provider \(([^)]*)\)", run.said)
    assert asked is not None, run.said
    ten = [*(one.typed for one in KEYED), "local"]
    assert sorted(asked[1].split(", ")) == sorted(ten)


@pytest.mark.parametrize(
    ("typed", "stored"), [("openai", "openai"), ("zai", "glm"), ("glm", "glm")]
)
def test_ac7_setup_that_asks_for_the_provider_takes_one_of_the_ten(
    typed: str, stored: str, setup_run: Callable[..., _SetupRun], tmp_path: Path
) -> None:
    """T23, and the control for the refusal: here the key is read and used."""
    (one,) = [p for p in KEYED if p.stored == stored]
    stdin = _LineInput(f"{typed}\n{one.key}\n")
    run = setup_run(stdin, *_ASKING, str(tmp_path / "ws"))
    assert stdin.left() == ""
    assert [key for _, key in run.catalog] == [one.key], run.said


def _plan(tmp_path: Path, *names: str) -> tuple[str, str]:
    path = tmp_path / "plan.json"
    rows = [{"provider": name, "models": [_MODEL]} for name in names]
    path.write_text(json.dumps({"workspace": str(tmp_path / "ws"), "providers": rows}))
    return ("--plan", str(path))


@pytest.mark.parametrize(
    "names",
    [("deepseek",), ("hopscotch",), ("openai", "deepseek")],
    ids=["catalog", "retired", "after-one-of-the-ten"],
)
@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
def test_ac7_a_setup_plan_with_a_provider_outside_the_ten_is_refused(
    names: tuple[str, ...],
    terminal: bool,
    setup_run: Callable[..., _SetupRun],
    prompts: list[str],
    tmp_path: Path,
) -> None:
    """T21."""
    stdin = _KeyInput(f"{_key('', 'outside')}\n", terminal=terminal)
    how = "--interactive" if terminal else "--no-interactive"
    run = setup_run(stdin, *_plan(tmp_path, *names), "--yes", how)

    assert run.done.exit_code != 0, run.said
    assert f"{names[-1]} {_REFUSED}" in run.said
    assert (stdin.asked, prompts) == (0, []), "a key was read before the refusal"
    assert run.applied == []


def test_ac7_a_setup_plan_with_one_of_the_ten_goes_on(
    setup_run: Callable[..., _SetupRun], tmp_path: Path
) -> None:
    """T23, and the control for the refusal of a plan."""
    stdin = _KeyInput(f"{KEYED[1].key}\n")
    run = setup_run(stdin, *_plan(tmp_path, "openai"), "--yes", "--no-interactive")
    assert stdin.asked > 0
    assert run.applied == [("openai",)], run.said


@pytest.fixture
def saved_deepseek(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The setup an older build saved, when it still took deepseek."""
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_workflow import (
        HandlerSetupWorkflow,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    workspace = tmp_path / "ws"
    saved = ModelSetupPlan.model_validate(
        {
            "workspace": workspace,
            "providers": [{"provider": "deepseek", "models": [_MODEL]}],
        }
    )
    monkeypatch.setattr(HandlerSetupWorkflow, "saved_plan", lambda *_: saved)
    return workspace


_SAVED = "The setup saved on this computer uses deepseek, which onex no longer sets up."


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The hidden prompts that opened at a terminal; each is given a key."""
    opened: list[str] = []

    def getpass(prompt: str = "") -> str:
        opened.append(prompt)
        return KEYED[1].key

    monkeypatch.setattr("omnimarket.nodes.node_onex_setup_effect.cli.getpass", getpass)
    return opened


@pytest.mark.parametrize("terminal", [False, True], ids=["pipe", "terminal"])
def test_ac7_a_saved_setup_does_not_read_a_key_for_a_provider_outside_the_ten(
    terminal: bool,
    saved_deepseek: Path,
    prompts: list[str],
    setup_run: Callable[..., _SetupRun],
) -> None:
    """T22."""
    stdin = _KeyInput(f"{_key('', 'outside')}\n", terminal=terminal)
    how = "--interactive" if terminal else "--no-interactive"
    again = ("--component", "delegation", "--workspace", str(saved_deepseek), "--yes")
    run = setup_run(stdin, "--action", "repair", how, *again)
    assert run.done.exit_code != 0, run.said
    assert _SAVED in run.said
    assert (stdin.asked, prompts) == (0, []), "a key was read before the refusal"
    assert run.applied == []


def test_ac7_the_way_out_of_a_saved_setup_works(
    saved_deepseek: Path, setup_run: Callable[..., _SetupRun]
) -> None:
    """T22: the command that the refusal names, with NAME and MODEL filled in."""
    again = ("--workspace", str(saved_deepseek), "--yes", "--no-interactive")
    refused = setup_run(_KeyInput(""), "--action", "repair", *again)
    named = re.search(r"Run onex setup (.*? MODEL)", refused.said)
    assert named is not None, refused.said
    way = named[1].replace("NAME", "openai").replace("MODEL", _MODEL).split()
    run = setup_run(_KeyInput(f"{KEYED[1].key}\n"), *way, *again)
    assert run.applied == [("openai",)], run.said


def test_ac7_a_list_the_unattended_setup_cannot_take_is_not_blamed_on_a_saved_one(
    setup_run: Callable[..., _SetupRun], tmp_path: Path
) -> None:
    """T22: this path takes one provider, and nothing is saved here."""
    stdin = _KeyInput(f"{KEYED[1].key}\n")
    done = _setup("openai,gemini", stdin, tmp_path / "home")
    said = " ".join(done.output.split())
    assert f"openai,gemini {_REFUSED}" in said
    assert "saved on this computer" not in said
    assert stdin.asked == 0


def test_ac7_adding_a_provider_names_the_saved_one_before_any_key_is_read(
    saved_deepseek: Path, setup_run: Callable[..., _SetupRun]
) -> None:
    """T22: the saved deepseek has no stored key, and openai is about to be added."""
    stdin = _LineInput(f"openai\n{KEYED[1].key}\n")
    run = setup_run(stdin, "--action", "configure", *_ASKING, str(saved_deepseek))
    assert _SAVED in run.said
    assert stdin.tell() == 0, "something was asked before the refusal"
    assert (run.catalog, run.applied) == ([], [])


def test_ac7_verify_is_not_refused(
    saved_deepseek: Path, setup_run: Callable[..., _SetupRun], tmp_path: Path
) -> None:
    """T23: it reads no key, so a person can still check what an older build set up."""
    path = tmp_path / "verify.json"
    rows = [{"provider": "deepseek", "models": [_MODEL]}]
    path.write_text(
        json.dumps(
            {"workspace": str(saved_deepseek), "providers": rows, "action": "verify"}
        )
    )
    stdin = _KeyInput(f"{_key('', 'outside')}\n")
    setup_run(stdin, "--plan", str(path), "--no-interactive")
    where = ("--workspace", str(saved_deepseek), "--no-interactive")
    run = setup_run(stdin, "--action", "verify", *where)
    assert run.applied == [("deepseek",), ("deepseek",)], run.said
    assert stdin.asked == 0


def test_ac7_a_saved_provider_with_its_key_lets_setup_go_on_with_one_of_the_ten(
    saved_deepseek: Path,
    setup_run: Callable[..., _SetupRun],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T23, up to the workflow: it is given both. The key saved earlier is read from
    onex's own store, and nobody is asked for it."""
    from omnimarket.nodes.node_onex_setup_effect import cli as setup_cli
    from omnimarket.nodes.node_onex_setup_effect import cli_workflow

    def kept(_saved: Any, provider: str, _url: str | None) -> SecretStr | None:
        return SecretStr("synthetic-kept") if provider == "deepseek" else None

    for module in (setup_cli, cli_workflow):
        monkeypatch.setattr(module, "stored_key_for_unchanged_provider", kept)
    monkeypatch.setattr(
        setup_cli, "_ask_choices", lambda *_, **__: ("openai", _MODEL, None)
    )
    run = setup_run(
        _KeyInput(f"{KEYED[1].key}\n"),
        *("--action", "configure", "--yes", *_ASKING, str(saved_deepseek)),
    )
    assert run.applied == [("deepseek", "openai")], run.said
