# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cloud takes no server address from a customer (OMN-28737, AC13).

And where one stands in a saved row all the same, work goes to a public address only.

Realistic failures, written before the code:

1.  An address is saved in the cloud, a public one included, at one of its three ways in;
    or a private, loopback, link-local or tailnet (RFC 6598) address is used.
2.  The same address in another form gets through: IPv4 inside IPv6, one number, hex,
    octal, a short form, other digits, a dot at the end.
3.  ``localhost`` or a single-word name inside the cluster gets through.
4.  A public name that points to such an address gets through, also when only one of its
    addresses is one, or when it cannot be looked up at all.
5.  The name points somewhere else after the save, or between the check and the request.
6.  A public server answers with a redirect to an inner address, and it is followed.
7.  The refusal comes after the key was stored, sent to the server or put in the text, or
    after the name was looked up: that alone tells the name's owner something.
8.  The refusal speaks of OmniNode's hardware instead of the customer's address.
9.  A key saved earlier with a public address breaks without a word, or its https
    certificate is no longer checked by its name.
10. A provider with an address of its own in the catalogue behaves differently.
11. onex on a person's own computer can no longer add or use a server there.
12. A save is refused with other words: without a connection name, for Local Provider, or
    for a hosted provider that was given an address.
13. Another request leaves before the guarded one: the question for the model list, which
    a call with a very short key counts as a call without one.
14. The check goes through one way and the request another: a proxy of the environment.

DNS and the last step of each connection are stand-ins: a public address leads to a
server of this test on loopback. All else is the real code, HTTP and TLS included.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import ssl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from click.testing import CliRunner
from omnibase_core.models.delegation.wire import ModelInferenceIntent
from pydantic import SecretBytes, SecretStr, ValidationError

from omnimarket.cli.cli_secret import models_group
from omnimarket.config import settings as settings_module
from omnimarket.handlers.openai_compatible_endpoint import stored_base_url
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.handlers.routing.byok_model_discovery import ModelByokModelDiscovery
from omnimarket.handlers.routing.byok_model_listing import list_byok_models
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.customer_key_terminus import (
    CustomerKeyRefusedError,
    EnumDelegationSurface,
)
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    delta,
)
from omnimarket.nodes.node_inference_credentials.handlers.handler_inference_credentials import (
    HandlerInferenceCredentials,
)
from omnimarket.nodes.node_inference_credentials.handlers.http_dependencies import (
    PublisherCredentialIntake,
)
from omnimarket.nodes.node_inference_credentials.models.model_inference_credentials_http import (
    EnumInferenceCredentialsOperation,
    ModelInferenceCredentialsRequest,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as effect,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    apply_credential_registered,
)
from omnimarket.nodes.node_workflow_gateway_effect.handlers.handler_tenant_key_register import (
    HandlerTenantKeyRegister,
)
from omnimarket.nodes.node_workflow_gateway_effect.models.model_workflow_http import (
    ModelTenantKeyRegisterCommand,
    ModelWorkflowCaller,
)
from omnimarket.projection.credential_publisher import (
    CredentialKeyRefusedError,
    ModelInferenceCredentialCreateRequest,
    ProtocolCredentialEventBus,
    register_inference_credential,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.routing.tenant_overlay_resolver import (
    ModelTenantRoutingOverlayBackend,
    resolve_tenant_overlay,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]

SENTENCE = (
    "The cloud does not take your own server's address. Use this server from onex."
)
NAME = "server.example.test"
PUBLIC = "93.184.216.34"
KEY = "made-up-key-omn28737"
MODEL = "own-model"

_real_lookup = socket.getaddrinfo
_real_connect = socket.create_connection
#: The suite replaces this read with an error, which would hide a connection from the
#: tests that look for one. The sockets are stand-ins there, so the real read is safe.
_real_list = byok_model_discovery.get_models_json


class Net:
    """The names this test knows, and every address a connection was opened to."""

    def __init__(self) -> None:
        self.names: dict[str, list[list[str]]] = {}
        self.dialled: list[str] = []
        self.silent: set[str] = set()

    def point(self, name: str, *answers: list[str]) -> None:
        """``name`` has these addresses; a further list is what the next lookup gets."""
        self.names[name] = list(answers)

    def lookup(self, host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        name = host.decode() if isinstance(host, bytes) else str(host)
        if name not in self.names:
            if name.replace(".", "").isdigit() or ":" in name:
                return _real_lookup(host, port, *args, **kwargs)
            raise socket.gaierror(socket.EAI_NONAME, "name not known")
        answers = self.names[name]
        found = answers.pop(0) if len(answers) > 1 else answers[0]
        return [
            (
                socket.AF_INET6 if ":" in one else socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (one, port or 0, 0, 0) if ":" in one else (one, port or 0),
            )
            for one in found
        ]

    def connect(self, address: Any, *args: Any, **kwargs: Any) -> socket.socket:
        host, port = address
        reached = self.lookup(host, port)[0][4][0]
        self.dialled.append(reached)
        if reached in self.silent:
            raise ConnectionRefusedError(111, "Connection refused")
        return _real_connect(("127.0.0.1", port), *args, **kwargs)


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Net:
    net = Net()
    monkeypatch.setattr(socket, "getaddrinfo", net.lookup)
    monkeypatch.setattr(socket, "create_connection", net.connect)
    return net


@contextmanager
def server(
    *, redirect_to: str | None = None, tls: ssl.SSLContext | None = None
) -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """An OpenAI-compatible stand-in: its port and what it was asked."""
    seen: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def _answer(self, body: dict[str, Any]) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(
                {
                    "path": self.path,
                    "host": self.headers.get("Host"),
                    "right_key": self.headers.get("Authorization") == f"Bearer {KEY}",
                }
            )
            raw = json.dumps(body).encode()
            self.send_response(307 if redirect_to else 200)
            if redirect_to:
                self.send_header("Location", redirect_to)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._answer({"data": [{"id": MODEL}]})

        def do_POST(self) -> None:
            self._answer(
                {
                    "model": MODEL,
                    "choices": [
                        {"message": {"content": "hello"}, "finish_reason": "stop"}
                    ],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                    },
                }
            )

    listening = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if tls is not None:
        listening.socket = tls.wrap_socket(listening.socket, server_side=True)
    thread = Thread(target=listening.serve_forever, daemon=True)
    thread.start()
    try:
        yield listening.server_port, seen
    finally:
        listening.shutdown()
        listening.server_close()
        thread.join(timeout=3)


def _request(**fields: Any) -> ModelInferenceCredentialCreateRequest:
    given: dict[str, Any] = {
        "name": "mine",
        "provider": "openai_compatible",
        "key_value": KEY,
        "models": [MODEL],
        "connection_id": "mine",
    }
    return ModelInferenceCredentialCreateRequest(**{**given, **fields})


async def _save(
    request: ModelInferenceCredentialCreateRequest, **options: Any
) -> tuple[Any, AsyncMock, AsyncMock]:
    store = AsyncMock()
    store.set_secret.return_value = True
    bus = AsyncMock(spec=ProtocolCredentialEventBus)
    saved = await register_inference_credential(
        request, tenant_id="acme", secret_store=store, event_bus=bus, **options
    )
    return saved, store, bus


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """Send one customer task through the step that calls the provider."""

    def run(url: str, *, tenant: str = "acme", key: str = KEY, **fields: Any) -> Any:
        monkeypatch.setattr(
            effect, "resolve_api_key", lambda ref: SecretStr(key) if ref else None
        )
        given: dict[str, Any] = {
            "base_url": url,
            "model": MODEL,
            "system_prompt": "",
            "prompt": "Say hello.",
            "max_tokens": 16,
            "timeout_seconds": 10.0,
            "correlation_id": uuid4(),
            "tenant_id": tenant,
            "api_key_ref": f"cred_{tenant}_openai_compatible_" + "0" * 32,
        }
        intent = ModelInferenceIntent(**{**given, **fields})
        return effect.HandlerInferenceIntent().handle(intent)

    return run


# --- the save ------------------------------------------------------------------

#: One address of each private block. A repository rule wants none written out.
HOME = str(IPv4Address((192 << 24) + (168 << 16) + (1 << 8) + 20))
CLUSTER = str(IPv4Address((10 << 24) + 5))
#: The block a tailnet uses, RFC 6598.
SHARED = IPv4Network(((100 << 24) + (64 << 16), 10))
OFFICE = str(IPv4Address((172 << 24) + (16 << 16) + (3 << 8) + 4))

#: What a person may type, and what the DNS of the test says about the names.
NOT_PUBLIC = [
    f"http://{HOME}:8000",
    f"http://{CLUSTER}",
    f"http://{OFFICE}",
    "http://127.0.0.1:8000",
    "http://169.254.169.254",
    "http://0.0.0.0:8000",
    f"http://{SHARED[1]}",
    f"http://{SHARED[-2]}:8000",
    "http://224.0.0.1",
    "http://[::1]:8000",
    "http://[fd00::20]",
    "http://[fe80::1]",
    f"http://[::ffff:{HOME}]",
    "http://[64:ff9b::c0a8:114]",
    "http://[::127.0.0.1]",
    "http://2130706433",
    "http://0x7f000001",
    "http://0177.0.0.1",
    "http://127.1",
    "http://0x7f.0.0.0x1",
    f"http://{HOME}.",
    "http://\uff11\uff12\uff17.0.0.1",
    "http://localhost:8000",
    "http://LOCALHOST.",
    "http://vllm:8000",
    "http://printer.local",
    "http://points-inside.example.test",
    "http://points-to-tailnet.example.test",
    "http://one-inside.example.test",
    "http://inside-by-ipv6.example.test",
    "http://one-inside-by-ipv6.example.test",
    "http://unknown.example.test",
]


def _inner_names(net: Net) -> None:
    net.point("points-inside.example.test", [CLUSTER])
    net.point("points-to-tailnet.example.test", [str(SHARED[257])])
    net.point("one-inside.example.test", [PUBLIC, HOME])
    net.point("inside-by-ipv6.example.test", ["fd00::20"])
    net.point("one-inside-by-ipv6.example.test", [PUBLIC, "fe80::1"])


@pytest.fixture
def no_contact(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every name lookup and every connection fails, and is written down."""
    tried: list[str] = []

    def fail(*args: Any, **_kwargs: Any) -> Any:
        tried.append(repr(args))
        raise AssertionError(f"contact with {args!r}")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    monkeypatch.setattr(socket, "create_connection", fail)
    monkeypatch.setattr(socket.socket, "connect", fail)
    monkeypatch.setattr(socket.socket, "connect_ex", fail)
    monkeypatch.setattr(byok_model_discovery, "get_models_json", _real_list)
    yield tried
    assert tried == []


def _body(**fields: Any) -> dict[str, Any]:
    given = {"name": "mine", "key_value": KEY, "models": [MODEL], **fields}
    return {name: value for name, value in given.items() if value is not None}


async def _by_the_api(body: dict[str, Any], store: Any, bus: Any) -> list[str]:
    """What onex-api does with a save: this request, then this function."""
    try:
        request = ModelInferenceCredentialCreateRequest.model_validate(body)
        await register_inference_credential(
            request, tenant_id="acme", secret_store=store, event_bus=bus
        )
    except ValidationError as refused:
        return [error["msg"] for error in refused.errors()]
    except CredentialKeyRefusedError as refused:
        # The web page has words of its own for this one outcome.
        known = refused.outcome == "BYOK_ENDPOINT_NOT_PUBLIC"
        return [str(refused) if known else refused.outcome]
    return ["saved"]


async def _by_the_mount(body: dict[str, Any], _store: Any, _bus: Any) -> list[str]:
    """The runtime's own route. Its store is the deployed one, and is not reached."""
    identity = AsyncMock()
    identity.resolve.return_value = SimpleNamespace(tenant_id=uuid4())
    answer = await HandlerInferenceCredentials(
        intake=PublisherCredentialIntake(), read_model=AsyncMock(), identity=identity
    ).handle(
        ModelInferenceCredentialsRequest(
            operation=EnumInferenceCredentialsOperation.CREATE,
            body=SecretBytes(json.dumps(body).encode()),
        )
    )
    assert answer.status_code == 422
    assert KEY not in answer.model_dump_json()
    assert isinstance(answer.body, dict)
    detail = answer.body["detail"]
    return [one["msg"] for one in detail] if isinstance(detail, list) else [str(detail)]


async def _by_the_gateway(body: dict[str, Any], store: Any, bus: Any) -> list[str]:
    """A signed-in ``onex secret register-tenant-key``."""
    caller = ModelWorkflowCaller(
        tenant_id=uuid4(),
        tenant_slug="acme",
        principal_id="u-1",
        authenticated_user_id="u-1",
    )
    answer = await HandlerTenantKeyRegister(secret_store=store, event_bus=bus).handle(
        ModelTenantKeyRegisterCommand(caller=caller, body=body)
    )
    assert answer.status_code == 422
    assert KEY not in answer.model_dump_json()
    return [str(answer.body["detail"])]


@pytest.mark.asyncio
@pytest.mark.parametrize("save", [_by_the_api, _by_the_mount, _by_the_gateway])
@pytest.mark.parametrize(
    "url", [f"https://{NAME}", f"http://{PUBLIC}:8000", *NOT_PUBLIC]
)
async def test_the_cloud_saves_no_server_address(
    url: str, save: Callable[..., Any], no_contact: list[str]
) -> None:
    store, bus = AsyncMock(), AsyncMock(spec=ProtocolCredentialEventBus)
    for provider in ("openai_compatible", "local", "gemini", "glm"):
        for connection in ("mine", None):
            body = _body(provider=provider, base_url=url, connection_id=connection)
            assert await save(body, store, bus) == [SENTENCE], (provider, connection)
    store.set_secret.assert_not_called()
    bus.publish_envelope.assert_not_called()
    assert no_contact == []


@pytest.mark.asyncio
async def test_the_recorder_sees_a_save_that_is_let_through(
    no_contact: list[str],
) -> None:
    """The control for the test above: the operator's way in asks the server."""
    request = _request(base_url=f"http://{PUBLIC}:8000")
    with contextlib.suppress(AssertionError):
        await _save(request, allow_custom_endpoint=True)
    assert PUBLIC in no_contact[0]
    no_contact.clear()


@pytest.mark.parametrize("provider", ["openai_compatible", "local"])
def test_the_cloud_asks_no_own_server_for_its_models(
    provider: str, no_contact: list[str]
) -> None:
    """The model list and the test of a saved key both end in this one function."""
    listing = list_byok_models(provider, KEY)
    assert (listing.outcome, listing.models) == ("unsupported", ())
    assert no_contact == []


# --- onex on the person's own computer ------------------------------------------


def models_add(
    argv: tuple[str, ...], url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str]:
    """Run ``onex models add ...`` for ``url``: what it said, and the address it stored."""
    provider = argv[2]
    setup = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
    credentials = "omnimarket.inference.local_byok_credential_adapter"
    state = tmp_path / "state"
    state.mkdir()
    (tmp_path / "home").mkdir()
    overlay = state / "bifrost_overrides.yaml"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(overlay))
    for module in (setup, credentials):
        monkeypatch.setattr(
            f"{module}.default_evidence_db_path", lambda: state / "delegation.sqlite"
        )
    monkeypatch.setattr(byok_model_discovery, "get_models_json", _real_list)

    def answered(backend_id: str, model: str | None = None) -> tuple[int, str, str]:
        receipt = tmp_path / "receipt.json"
        said = {
            "status": "success",
            "backend_id": backend_id,
            "model": model or MODEL,
            "endpoint": f"{url}/v1/chat/completions",
        }
        receipt.write_text(json.dumps(said), encoding="utf-8")
        return 0, "hello\n", f"receipt: {receipt}\n"

    monkeypatch.setattr(f"{setup}.run_pinned_delegation", answered)
    done = CliRunner().invoke(
        models_group, list(argv[1:]), input=None if provider == "local" else KEY
    )
    assert done.exit_code == 0, done.output
    return done.output, (
        overlay.read_text(encoding="utf-8")
        if provider == "local"
        else str(stored_base_url(provider))
    )


@pytest.mark.parametrize("provider", ["local", "openai_compatible"])
def test_onex_still_takes_an_address_of_this_network(
    provider: str, net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``onex models add`` for Local Provider and OpenAI-Compatible, as a person runs it."""
    with server() as (port, seen):
        url = f"http://{HOME}:{port}"
        argv = ("models", "add", provider, "--url", url, "--model", MODEL)
        said, stored = models_add(argv, url, tmp_path, monkeypatch)
    assert url in stored
    assert SENTENCE not in said
    assert set(net.dialled) == {HOME}
    assert {one["path"] for one in seen} == {"/v1/models"}


# --- the run -------------------------------------------------------------------


@pytest.mark.parametrize("url", NOT_PUBLIC[:-1])
def test_a_task_never_reaches_an_address_that_is_not_public(
    url: str, net: Net, ask: Callable[..., Any]
) -> None:
    """Also when the row says so: rows are data, and a name can move after the save."""
    _inner_names(net)
    answer = ask(f"{url}/v1/chat/completions")
    assert answer.error_message == SENTENCE
    assert answer.content == ""
    assert net.dialled == []


@pytest.mark.parametrize("model", [MODEL, "another-model"])
@pytest.mark.parametrize("key", ["lm-1234", "abc", "       x", "   "])
def test_a_short_key_is_no_way_to_an_inner_server(
    key: str, model: str, net: Net, ask: Callable[..., Any]
) -> None:
    """The question for the model list comes before the task, so it is guarded too."""
    net.point(NAME, [CLUSTER])
    with server() as (port, seen):
        by_name = ask(f"http://{NAME}:{port}/v1/chat/completions", key=key, model=model)
        written = ask(f"http://127.0.0.1:{port}/v1/x", key=key, model=model)
    assert (by_name.error_message, written.error_message) == (SENTENCE, SENTENCE)
    assert seen == []
    assert net.dialled == []


@pytest.mark.parametrize(
    ("key", "fields"),
    [
        pytest.param(KEY, {}, id="a-key-to-a-guarded-server"),
        pytest.param("lm-1234", {}, id="a-short-key-to-a-guarded-server"),
        pytest.param(
            KEY,
            {"route": OWN_MACHINE_ROUTE, "provider": "m1"},
            id="a-key-without-the-guard",
        ),
    ],
)
def test_the_guard_or_a_key_is_enough_to_send_the_task_only(
    key: str, fields: dict[str, Any], net: Net, ask: Callable[..., Any]
) -> None:
    """Either one stops the question for the model list; the next test has neither."""
    net.point(NAME, [PUBLIC])
    with server() as (port, seen):
        answer = ask(f"http://{NAME}:{port}/v1/chat/completions", key=key, **fields)
    assert answer.content == "hello", answer.error_message
    assert [one["path"] for one in seen] == ["/v1/chat/completions"]


def test_a_model_without_a_key_is_still_asked_for_its_list(
    net: Net, ask: Callable[..., Any]
) -> None:
    """A model on the person's own computer: a wrong name is told, not answered."""
    with server() as (port, seen):
        answer = ask(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            api_key_ref=None,
            model="another-model",
        )
    assert "model_attribution_mismatch" in answer.error_message
    assert {one["path"].split("?")[0] for one in seen} == {"/v1/models"}


@pytest.mark.parametrize("key", [None, KEY], ids=["no-key", "a-key"])
@pytest.mark.parametrize("workspace", [None, "wrkspc_made_up"], ids=["-", "workspace"])
@pytest.mark.parametrize("guarded", [False, True], ids=["-", "guarded"])
def test_only_a_call_with_nothing_private_and_no_guard_asks_for_the_list(
    guarded: bool,
    workspace: str | None,
    key: str | None,
    ask: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard, a key, the workspace of a key (OMN-26688): each stops the question."""
    asked: list[str] = []

    def models(url: str, **_: Any) -> None:
        asked.append(url)

    monkeypatch.setattr(effect.transport, "get_served_model_ids", models)
    way = {"transport": httpx.HTTPTransport()} if guarded else {}
    monkeypatch.setattr(
        effect, "CUSTOMER_SERVER_CALL", SimpleNamespace(handle=lambda *_a, **_k: way)
    )
    fields: dict[str, Any] = {} if key else {"api_key_ref": None}
    if workspace:
        header = "x-made-up-workspace"
        row = resolve_byok_provider_backend("openrouter")
        assert row is not None
        monkeypatch.setattr(
            effect,
            "resolve_byok_backend_by_endpoint",
            lambda _url: row.model_copy(update={"workspace_header": header}),
        )
        fields["extra_headers"] = {header: workspace}
    with server() as (port, seen):
        url = f"http://127.0.0.1:{port}/v1/chat/completions"
        answer = ask(url, key=key or "", **fields)
    assert answer.content == "hello", answer.error_message
    assert [one["path"].split("?")[0] for one in seen] == ["/v1/chat/completions"]
    assert asked == ([] if guarded or workspace or key else [url])


def _proxy(monkeypatch: pytest.MonkeyPatch, net: Net, port: int) -> str:
    """The environment names a proxy for everything. Its address."""
    address = "93.184.216.99"
    net.point("proxy.example.test", [address])
    for name in [one for one in os.environ if one.lower().endswith("_proxy")]:
        monkeypatch.delenv(name)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://proxy.example.test:{port}")
    return address


def test_a_customers_server_is_not_asked_through_a_proxy(
    net: Net, ask: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A proxy looks the name up itself, so the check would be worth nothing."""
    net.point(NAME, [PUBLIC])
    with server() as (port, seen), server() as (proxy_port, through_proxy):
        _proxy(monkeypatch, net, proxy_port)
        answer = ask(f"http://{NAME}:{port}/v1/chat/completions")
    assert answer.content == "hello", answer.error_message
    assert net.dialled == [PUBLIC]
    assert len(seen) == 1
    assert through_proxy == []


def test_a_name_that_moves_between_the_check_and_the_request_stays_public(
    net: Net, ask: Callable[..., Any]
) -> None:
    net.point(NAME, [PUBLIC], [CLUSTER])
    with server() as (port, seen):
        answer = ask(f"http://{NAME}:{port}/v1/chat/completions")
    assert answer.content == "hello"
    assert net.dialled == [PUBLIC]
    assert len(seen) == 1


def test_the_next_public_address_of_a_name_is_tried(
    net: Net, ask: Callable[..., Any]
) -> None:
    net.point(NAME, ["93.184.216.35", PUBLIC])
    net.silent = {"93.184.216.35"}
    with server() as (port, seen):
        answer = ask(f"http://{NAME}:{port}/v1/chat/completions")
    assert answer.content == "hello", answer.error_message
    assert net.dialled == ["93.184.216.35", PUBLIC]
    assert len(seen) == 1


def test_a_redirect_is_not_followed(net: Net, ask: Callable[..., Any]) -> None:
    net.point(NAME, [PUBLIC])
    with (
        server() as (inner, asked_inside),
        server(redirect_to=f"http://127.0.0.1:{inner}/v1/x") as (port, seen),
    ):
        answer = ask(f"http://{NAME}:{port}/v1/chat/completions")
    assert len(seen) == 1
    assert asked_inside == []
    assert net.dialled == [PUBLIC]
    assert "307" in answer.error_message


def test_a_name_that_is_not_found_is_an_outage_not_a_wrong_address(
    net: Net, ask: Callable[..., Any]
) -> None:
    answer = ask("https://unknown.example.test/v1/chat/completions")
    assert answer.error_message
    assert answer.error_message != SENTENCE
    assert net.dialled == []


def _certificate(folder: Path, name: str) -> tuple[Path, Path]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = folder / f"{name}.pem", folder / f"{name}.key"
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


@pytest.mark.parametrize("certified", [NAME, "someone-else.example.test"])
def test_https_checks_the_certificate_by_the_servers_name(
    certified: str,
    net: Net,
    ask: Callable[..., Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    net.point(NAME, [PUBLIC])
    cert_file, key_file = _certificate(tmp_path, certified)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert_file, key_file)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_file))
    with server(tls=context) as (port, seen):
        answer = ask(f"https://{NAME}:{port}/v1/chat/completions")
    if certified == NAME:
        assert answer.content == "hello", answer.error_message
        assert seen[0]["host"] == f"{NAME}:{port}"
    else:
        assert "certificate" in answer.error_message.lower()
        assert seen == []


@pytest.mark.parametrize(
    ("runtime_tenant", "fields"),
    [
        pytest.param("acme", {}, id="the-runtime-of-this-person"),
        pytest.param("", {"tenant": "omninode"}, id="our-own-work"),
        pytest.param("", {"api_key_ref": None}, id="a-model-without-a-key"),
        pytest.param("", {"route": OWN_MACHINE_ROUTE, "provider": "m1"}, id="machine"),
    ],
)
def test_a_persons_own_computer_may_use_any_address(
    runtime_tenant: str,
    fields: dict[str, Any],
    net: Net,
    ask: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured = settings_module.get_settings().model_copy(
        update={"onex_tenant_id": runtime_tenant}
    )
    monkeypatch.setattr(settings_module, "get_settings", lambda: configured)
    with server() as (port, seen):
        answer = ask(f"http://127.0.0.1:{port}/v1/chat/completions", **fields)
    assert answer.content == "hello", answer.error_message
    assert "/v1/chat/completions" in seen[-1]["path"]


# --- the ten providers ---------------------------------------------------------

HOSTED = [
    "gemini",
    "openai",
    "openrouter",
    "reflection",
    "anthropic",
    "glm",
    "opencode",
    "opencode-go",
]


def _route(row: Any, surface: EnumDelegationSurface) -> Any:
    return delta(
        ModelDelegationRequest(
            correlation_id=uuid4(),
            task_type="code_generation",
            prompt="Say hello.",
            emitted_at=datetime.now(UTC),
            tenant_id="acme",
        ),
        tenant_overlay=row,
        surface=surface,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", HOSTED)
async def test_a_hosted_provider_is_saved_and_routed_as_before(
    provider: str, net: Net, tmp_path: Path
) -> None:
    plan = "general_api" if provider == "glm" else None
    backend = resolve_byok_provider_backend(provider, plan=plan)
    assert backend is not None
    discover = AsyncMock(
        return_value=ModelByokModelDiscovery(
            provider=provider, plan=backend.plan, outcome="resolved", model=MODEL
        )
    )
    saved, store, bus = await _save(
        _request(provider=provider, plan=plan, connection_id=None),
        model_discoverer=discover,
    )
    assert store.set_secret.await_args.args == (saved.api_key_ref, KEY)
    db = SqliteDatabaseAdapter(tmp_path / "rows.sqlite")
    event = bus.publish_envelope.await_args.args[0].payload.model_dump(mode="json")
    assert apply_credential_registered(event, db)
    row = resolve_tenant_overlay(db, tenant_id="acme", task_type="code_generation")
    decision = _route(row, EnumDelegationSurface.CLOUD)
    assert decision.endpoint_url == backend.endpoint_url
    # A catalogue address is no customer's address: nothing is looked up for it.
    assert net.dialled == []


@pytest.mark.parametrize("provider", HOSTED)
def test_a_hosted_provider_is_called_as_before(
    provider: str,
    net: Net,
    ask: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the proxy, where there is one, and with no lookup of ours."""
    backend = resolve_byok_provider_backend(
        provider, plan="general_api" if provider == "glm" else None
    )
    assert backend is not None
    with server() as (proxy_port, _seen):
        proxy = _proxy(monkeypatch, net, proxy_port)
        answer = ask(backend.endpoint_url)
    # The stand-in is no real proxy: the call ends there, and reaches no provider.
    assert answer.content == ""
    assert set(net.dialled) == {proxy}


def test_local_provider_stays_refused() -> None:
    with pytest.raises(ValidationError, match="not a provider a key may be"):
        _request(provider="local", connection_id=None)


@pytest.mark.asyncio
async def test_a_saved_server_answers_a_task_until_its_name_points_inside(
    net: Net, ask: Callable[..., Any], tmp_path: Path
) -> None:
    """A row with an address in the cloud: route, request, answer; then the name moves.

    No customer can save one. An operator can, and such a row is not cut off here.
    """
    net.point(NAME, [PUBLIC])
    db = SqliteDatabaseAdapter(tmp_path / "rows.sqlite")
    with server() as (port, seen):
        saved, _store, bus = await _save(
            _request(base_url=f"http://{NAME}:{port}"), allow_custom_endpoint=True
        )
        event = bus.publish_envelope.await_args.args[0].payload.model_dump(mode="json")
        assert apply_credential_registered(event, db)
        row = resolve_tenant_overlay(db, tenant_id="acme", task_type="code_generation")
        decision = _route(row, EnumDelegationSurface.CLOUD)
        assert decision.endpoint_url == f"http://{NAME}:{port}/v1/chat/completions"
        assert decision.api_key_ref == saved.api_key_ref
        fields = {"api_key_ref": decision.api_key_ref}
        first = ask(decision.endpoint_url, **fields)
        net.point(NAME, [CLUSTER])
        asked = len(seen)
        second = ask(decision.endpoint_url, **fields)
        assert len(seen) == asked
    assert first.content == "hello", first.error_message
    assert all(one["right_key"] for one in seen)
    assert second.error_message == SENTENCE
    assert set(net.dialled) == {PUBLIC}

    (tmp_path / "own-server-proof.json").write_text(
        json.dumps(
            {
                "route": decision.endpoint_url,
                "asked": seen,
                "dialled": net.dialled,
                "after_the_name_moved": second.error_message,
            },
            indent=2,
        )
    )


def test_a_customers_server_without_a_key_is_never_asked_from_the_cloud() -> None:
    """The request step does not guard a call without a key: routing refuses it."""
    row = ModelTenantRoutingOverlayBackend(
        tenant_id="acme",
        task_type="code_generation",
        backend_id="mine",
        provider="openai_compatible",
        endpoint_url="http://points-inside.example.test/v1/chat/completions",
        model_name=MODEL,
        secret_ref=None,
        timeout_ms=None,
        max_tokens=None,
    )
    with pytest.raises(CustomerKeyRefusedError):
        _route(row, EnumDelegationSurface.CLOUD)


def test_a_private_row_is_refused_in_the_cloud_and_used_at_home(tmp_path: Path) -> None:
    db = SqliteDatabaseAdapter(tmp_path / "rows.sqlite")
    apply_credential_registered(
        {
            "api_key_ref": "cred_acme_openai_compatible_" + "0" * 32,
            "tenant_id": "acme",
            "provider": "openai_compatible",
            "name": "mine",
            "metadata": {"base_url": f"http://{SHARED[9]}", "connection_id": "mine"},
            "models": [MODEL],
        },
        db,
    )
    row = resolve_tenant_overlay(db, tenant_id="acme", task_type="code_generation")
    with pytest.raises(CustomerKeyRefusedError) as refused:
        _route(row, EnumDelegationSurface.CLOUD)
    for text in (refused.value.refusal.message, str(refused.value)):
        assert SENTENCE in text
        assert "lab hardware" not in text
    assert _route(row, EnumDelegationSurface.CUSTOMER_LOCAL).endpoint_url == (
        f"http://{SHARED[9]}/v1/chat/completions"
    )
