# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex finds the model servers on this computer (OMN-26620 AC190).

The stand-ins answer as the real servers do: Ollama's ``owned_by`` is a namespace and its
list is ``null`` before the first model, llama.cpp and vLLM name themselves, LM Studio says
``organization_owner``, and MLX's server, which also uses port 8080, names nobody.

Failure modes, listed before the code:

L1  a server that answers is not offered, or is offered under another one's name
L2  another program on the port is offered, or a silent one holds onex up
L3  another computer is asked: through a proxy setting, a redirect, or a name lookup
L4  a key goes along with the question
L5  something is added without a yes: by looking, in a script, or after a no
L6  a server that is already added is offered again
L7  Ollama before its first model reads as a broken server
L8  ``onex models add ollama`` with Ollama stopped fails without saying what to do
L9  onex asks other ports than the ones the servers use
L10 an address that works in a browser, such as HTTP://127.0.0.1:11434, is refused
L11 with a proxy set, adding, testing or running a model of this computer asks the
    proxy, or a model anywhere else no longer goes through it
L12 a server that needs a moment to answer, on a busy computer, reads as not there
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from tests.unit.cli.test_local_failed_skip_omn26620 import _Pinned, pinned, state

pytestmark = pytest.mark.unit

__all__ = ["pinned", "pytestmark", "state"]

PROXIES = ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
OWNERS = {
    "Ollama": "library",
    "LM Studio": "organization_owner",
    "llama.cpp": "llamacpp",
    "vLLM": "vllm",
}


def _listing(owner: Any, *models: str) -> bytes:
    more = {"owned_by": owner} if owner else {}
    rows = [{"id": m, "object": "model", "created": 1, **more} for m in models]
    return json.dumps({"object": "list", "data": rows or None}).encode()


class _StandIn:
    """A server on a free port of this computer that keeps what it was asked."""

    def __init__(
        self, body: bytes, status: int = 200, wait: float = 0, **headers: str
    ) -> None:
        self.asked: list[tuple[str, str, dict[str, str]]] = []
        mine = self

        class Answer(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                mine.asked.append((self.command, self.path, dict(self.headers)))
                time.sleep(wait)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_: Any) -> None:
                pass

        for verb in ("POST", "CONNECT"):  # kept too, whatever onex asks with
            setattr(Answer, f"do_{verb}", Answer.do_GET)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture(autouse=True)
def own_limit(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Time enough for every answer, for a busy computer may stand still for seconds; a
    test about the time itself calls for onex's own limit."""
    from omnimarket.nodes.node_model_setup_effect.handlers import local_server_search

    own = local_server_search._look
    patient = {**own(), "answer_within_seconds": 60}
    monkeypatch.setattr(local_server_search, "_look", lambda: patient)
    return lambda: monkeypatch.setattr(local_server_search, "_look", own)


@pytest.fixture
def stand_in() -> Iterator[Callable[..., _StandIn]]:
    started: list[_StandIn] = []

    def start(*args: Any, **headers: str) -> _StandIn:
        started.append(_StandIn(*args, **headers))
        return started[-1]

    yield start
    for server in started:
        server.stop()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture
def ports(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """The four known servers, each on the port given; one not given is not running."""
    from omnimarket.nodes.node_model_setup_effect.handlers import local_server_search

    known = local_server_search.server_kinds()
    monkeypatch.setattr(local_server_search, "known_servers", lambda: ())

    def put(**here: int) -> None:
        moved = tuple(
            server.model_copy(
                update={"port": here.get(server.typed[0], 0) or _free_port()}
            )
            for server in known
        )
        monkeypatch.setattr(local_server_search, "known_servers", lambda: moved)

    return put


def _find(added: tuple[str, ...] = ()) -> list[tuple[str, str, tuple[str, ...]]]:
    from omnimarket.nodes.node_model_setup_effect.handlers.local_server_search import (
        find_local_servers,
        not_added,
    )

    found = not_added(find_local_servers(), added)
    return [(server.name, server.base_url, server.models) for server in found]


def _add(*args: str, typed: str | None = None) -> Any:
    return CliRunner().invoke(models_group, ["add", *args], input=typed)


def _stored(state: Path) -> list[tuple[str, str]]:
    path = state / "bifrost_overrides.yaml"
    if not path.exists():
        return []
    rows = yaml.safe_load(path.read_text("utf-8")).get("backends") or []
    return [(row["endpoint_url"], row["model_name"]) for row in rows]


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnimarket.cli.cli_secret._stdin_is_tty", lambda: True)


# -- what is found ---------------------------------------------------------------


def test_ac190_onex_knows_each_servers_own_port() -> None:
    """L9: the ports Ollama, LM Studio, llama.cpp and vLLM use unless told otherwise."""
    from omnimarket.nodes.node_model_setup_effect.handlers.local_server_search import (
        server_kinds,
    )

    assert {s.name: s.port for s in server_kinds()} == {
        "Ollama": 11434,
        "LM Studio": 1234,
        "llama.cpp": 8080,
        "vLLM": 8000,
    }


def test_ac190_every_server_that_answers_is_offered_by_name(
    stand_in: Callable[..., _StandIn], ports: Callable[..., None]
) -> None:
    """L1, L4."""
    up = {
        name: stand_in(_listing(owner, "m-1", "m-2")) for name, owner in OWNERS.items()
    }
    ports(
        ollama=up["Ollama"].port,
        lmstudio=up["LM Studio"].port,
        llamacpp=up["llama.cpp"].port,
        vllm=up["vLLM"].port,
    )
    assert _find() == [(name, up[name].url, ("m-1", "m-2")) for name in OWNERS]
    for server in up.values():
        [(method, path, headers)] = server.asked
        assert (method, path) == ("GET", "/v1/models")
        sent = {name.lower() for name in headers}
        assert sent <= {"host", "accept-encoding", "accept", "connection", "user-agent"}


@pytest.mark.parametrize("owner", [None, {"team": 1}, ["vllm"]], ids=str)
def test_ac190_the_name_comes_from_the_server_and_not_only_from_its_port(
    owner: Any, stand_in: Callable[..., _StandIn], ports: Callable[..., None]
) -> None:
    """L1: vLLM on llama.cpp's port, and a server that names nobody on vLLM's."""
    vllm = stand_in(_listing("vllm", "m-1"))
    mlx = stand_in(_listing(owner, "m-2"))
    ports(llamacpp=vllm.port, vllm=mlx.port)
    assert _find() == [
        ("vLLM", vllm.url, ("m-1",)),
        ("Model server", mlx.url, ("m-2",)),
    ]


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"<html>my own web page</html>", 200),
        (b'{"data": [{"id": "row-1"}]}', 200),  # some other program's list
        (b'{"object": "list", "data": {"id": "m"}}', 200),
        (b'{"object": "list", "data": [{"id": 7}, {"id": "a\\u001b[2Jb"}]}', 200),
        (b'{"object": "list", "data": ["m"]}', 200),
        (b'{"object": "list"}', 200),
        (b"[1, 2]", 200),
        (_listing("llamacpp", "m-1"), 401),
        (_listing("llamacpp", "m-1"), 404),
        (_listing("llamacpp", "m-1") + b" " * 3_000_000, 200),
    ],
    ids=[
        "page",
        "other list",
        "no rows",
        "no names",
        "bare names",
        "no list",
        "array",
        "key wanted",
        "not found",
        "no end in sight",
    ],
)
def test_ac190_another_program_on_the_port_is_not_offered(
    body: bytes,
    status: int,
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
) -> None:
    """L2."""
    other = stand_in(body, status)
    ports(ollama=other.port, llamacpp=other.port)
    assert _find() == []
    assert other.asked


@pytest.mark.parametrize("says", [b"", b"HTTP/1.1 200 OK\r\n"], ids=["silent", "half"])
def test_ac190_a_program_that_never_answers_does_not_hold_onex_up(
    says: bytes,
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    own_limit: Callable[[], None],
) -> None:
    """L2: it takes the call and says nothing, or never ends; the others still show."""
    ollama = stand_in(_listing("library", "m-1"))
    with socket.create_server(("127.0.0.1", 0)) as quiet:

        def drip() -> None:
            try:
                line, _ = quiet.accept()
                with line:
                    line.sendall(says)
                    for _ in range(300):
                        time.sleep(0.1)
                        if says:
                            line.sendall(b"X-More: y\r\n")
            except OSError:
                return

        threading.Thread(target=drip, daemon=True).start()
        ports(ollama=ollama.port, vllm=quiet.getsockname()[1])
        own_limit()
        for _ in range(3):  # this computer may be busy too
            began = time.monotonic()
            found = [name for name, _, _ in _find()]
            assert time.monotonic() - began < 8
            if found:
                break
        assert found == ["Ollama"]


def test_ac190_a_server_that_needs_a_moment_is_offered(
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    own_limit: Callable[[], None],
) -> None:
    """L12."""
    ollama = stand_in(_listing("library", "m-1"), wait=2)
    ports(ollama=ollama.port)
    own_limit()
    assert any(_find() for _ in range(3))  # this computer may be busy too


def test_ac190_no_other_computer_is_asked(
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L3: every address onex calls is this computer's own."""
    elsewhere = stand_in(_listing("library", "from-elsewhere"))
    moved = stand_in(b"", 302, Location=f"{elsewhere.url}/v1/models")
    ollama = stand_in(_listing("library", "m-1"))
    for name in PROXIES:
        monkeypatch.setenv(name, elsewhere.url)
    called: list[Any] = []
    real = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> None:
        called.append(address[0])
        real(self, address)

    def no_lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        assert host == "127.0.0.1", f"onex looked up {host}"
        return found(host, *args, **kwargs)

    found = socket.getaddrinfo
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", no_lookup)
    ports(ollama=ollama.port, lmstudio=moved.port)
    assert _find() == [("Ollama", ollama.url, ("m-1",))]
    assert set(called) == {"127.0.0.1"}
    assert elsewhere.asked == []


#: Every way onex asks a server something, by what it wants to know.
ASKS: dict[str, Callable[[Any, str], object]] = {
    "is it up": lambda onex, url: onex.probe_health(url, attempts=1),
    "what it serves": lambda onex, url: onex.probe_served_models(url),
    "its list": lambda onex, url: onex.get_provider_json(url=url, timeout_seconds=9),
    "a task": lambda onex, url: onex.post_chat_completion(
        endpoint_url=url, payload={"model": "m-1"}, timeout_seconds=9
    ),
}


def _through(proxy: _StandIn, monkeypatch: pytest.MonkeyPatch) -> Any:
    """onex on a computer that sends everything through ``proxy``."""
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport

    for name in PROXIES:
        monkeypatch.setenv(name, proxy.url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    return transport


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "0.0.0.0"])
@pytest.mark.parametrize("what", ASKS)
def test_ac190_a_model_of_this_computer_is_asked_itself(
    what: str,
    host: str,
    stand_in: Callable[..., _StandIn],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L11: the proxy would send the task to another computer, or refuse it."""
    server, proxy = stand_in(_listing("library", "m-1")), stand_in(b"{}")
    onex = _through(proxy, monkeypatch)
    ASKS[what](onex, f"http://{host}:{server.port}/v1/chat/completions")
    assert (len(server.asked), proxy.asked) == (1, [])


@pytest.mark.parametrize("what", ASKS)
def test_ac190_a_model_elsewhere_still_goes_through_the_proxy(
    what: str, stand_in: Callable[..., _StandIn], monkeypatch: pytest.MonkeyPatch
) -> None:
    """L11 control: behind a company's proxy it is the only way out."""
    proxy = stand_in(_listing("library", "m-1"))
    onex = _through(proxy, monkeypatch)
    ASKS[what](onex, "http://models.example.test/v1/chat/completions")
    [(_, address, _)] = proxy.asked
    assert address.startswith("http://models.example.test/")


def test_ac190_adding_a_found_server_asks_no_proxy(
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L11: the model added is one the server lists, not one the proxy answers with."""
    ollama = stand_in(_listing("library", "m-1"))
    proxy = stand_in(_listing("library", "somewhere-else"))
    _through(proxy, monkeypatch)
    ports(ollama=ollama.port)
    done = _add("ollama", "--model", "m-1")
    assert done.exit_code == 0, done.output
    assert [model for _, model in _stored(state)] == ["m-1"]
    assert proxy.asked == []


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_ac190_a_server_already_added_is_not_offered_again(
    host: str, stand_in: Callable[..., _StandIn], ports: Callable[..., None]
) -> None:
    """L6: and one on another computer's same port hides nothing."""
    ollama = stand_in(_listing("library", "m-1"))
    ports(ollama=ollama.port)
    assert _find((f"http://{host}:{ollama.port}/v1",)) == []
    assert len(_find((f"http://192.0.2.7:{ollama.port}",))) == 1


# -- onex models add -------------------------------------------------------------


def test_ac190_a_script_is_told_and_nothing_is_added(
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
) -> None:
    """L5."""
    ollama = stand_in(_listing("library", "m-1", "m-2"))
    ports(ollama=ollama.port)
    done = _add("local")
    assert done.exit_code == 1, done.output
    assert "Ollama" in done.output
    assert f"onex models add local --url {ollama.url} --model" in done.output
    assert _stored(state) == []


def test_ac190_with_no_server_running_add_local_says_how(
    ports: Callable[..., None], state: Path, terminal: None
) -> None:
    ports()
    done = _add("local")
    assert done.exit_code == 1
    assert "onex models add local --url <address> --model <name>" in done.output
    assert _stored(state) == []


@pytest.mark.parametrize(
    ("typed", "added"), [("n\n1\n", False), ("\n1\n", True), ("y\n2\n", True)]
)
def test_ac190_in_a_terminal_it_is_added_only_after_a_yes(
    typed: str,
    added: bool,
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
    terminal: None,
) -> None:
    """L5: one server found is a yes or no, then its models; a no ends it there."""
    ollama = stand_in(_listing("library", "m-1", "m-2"))
    ports(ollama=ollama.port)
    done = _add("local", typed=typed)
    assert "Ollama" in done.output
    assert ollama.url in done.output
    assert done.exit_code == (0 if added else 1), done.output
    assert ("Nothing was saved" in done.output) is not added
    picked = "m-2" if "2" in typed else "m-1"
    want = [(f"{ollama.url}/v1/chat/completions", picked)] if added else []
    assert _stored(state) == want


def test_ac190_of_several_servers_the_person_picks_one(
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
    terminal: None,
) -> None:
    ollama = stand_in(_listing("library", "m-1"))
    studio = stand_in(_listing("organization_owner", "m-2"))
    ports(ollama=ollama.port, lmstudio=studio.port)
    none = _add("local", typed="0\n1\n")
    assert none.exit_code == 1, none.output
    assert "Nothing was saved" in none.output
    assert _stored(state) == []
    done = _add("local", typed="2\n1\n")
    assert done.exit_code == 0, done.output
    assert _stored(state) == [(f"{studio.url}/v1/chat/completions", "m-2")]


@pytest.mark.parametrize(
    ("typed", "own"),
    [
        ("ollama", "ollama"),
        ("Ollama", "ollama"),
        ("lmstudio", "lmstudio"),
        ("lm-studio", "lmstudio"),
        ("llama.cpp", "llamacpp"),
        ("llamacpp", "llamacpp"),
        ("vllm", "vllm"),
    ],
)
def test_ac190_a_server_is_added_by_its_name(
    typed: str,
    own: str,
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
) -> None:
    """AC193 too: ``onex models add ollama``. Naming it is the yes for the server."""
    owner = {"lmstudio": "organization_owner", "ollama": "library"}.get(own, own)
    server = stand_in(_listing(owner, "m-1", "m-2"))
    ports(**{own: server.port})
    done = _add(typed, "--model", "m-2")
    assert done.exit_code == 0, done.output
    assert _stored(state) == [(f"{server.url}/v1/chat/completions", "m-2")]


def test_ac190_a_named_server_in_a_script_still_needs_its_model(
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
) -> None:
    """L5: a script never has a model picked for it."""
    ports(ollama=stand_in(_listing("library", "m-1", "m-2")).port)
    done = _add("ollama")
    assert done.exit_code == 1
    assert "m-1, m-2" in done.output
    assert "--model" in done.output
    assert _stored(state) == []


def test_ac190_a_named_server_that_is_stopped_says_so(
    stand_in: Callable[..., _StandIn], ports: Callable[..., None], state: Path
) -> None:
    """L8: and another server that does answer is not taken for it."""
    ports(vllm=stand_in(_listing("vllm", "m-1")).port)
    done = _add("ollama", "--model", "m-1")
    assert done.exit_code == 1
    assert "Ollama does not answer on this computer" in done.output
    assert "onex models add local --url" in done.output
    assert "not a provider" not in done.output
    assert _stored(state) == []


def test_ac190_a_named_server_at_another_address_is_a_local_provider(
    stand_in: Callable[..., _StandIn],
    ports: Callable[..., None],
    state: Path,
    pinned: _Pinned,
) -> None:
    """``onex models add ollama --url ...``: the address given is the one used."""
    usual, given = (stand_in(_listing("library", "m-1")) for _ in range(2))
    ports(ollama=usual.port)
    done = _add("ollama", "--url", given.url, "--model", "m-1")
    assert done.exit_code == 0, done.output
    assert _stored(state) == [(f"{given.url}/v1/chat/completions", "m-1")]
    assert usual.asked == []


def test_ac190_an_address_typed_in_capitals_is_the_same_server(
    stand_in: Callable[..., _StandIn], state: Path, pinned: _Pinned
) -> None:
    """L10."""
    server = stand_in(_listing("library", "m-1"))
    typed = server.url.replace("http", "HTTP")
    done = _add("local", "--url", typed, "--model", "m-1")
    assert done.exit_code == 0, done.output
    assert _stored(state) == [(f"{server.url}/v1/chat/completions", "m-1")]


def test_ac190_ollama_before_its_first_model_is_not_a_fault(
    stand_in: Callable[..., _StandIn], ports: Callable[..., None], state: Path
) -> None:
    """L7: its list is null until a model is pulled."""
    ollama = stand_in(_listing("library"))
    ports(ollama=ollama.port)
    assert _find() == [("Ollama", ollama.url, ())]
    done = _add("ollama")
    assert done.exit_code == 1
    assert "no models" in done.output
    assert _stored(state) == []


def test_ac190_the_bare_name_says_how_to_add_it() -> None:
    """``onex models ollama`` is answered as ``onex models gemini`` is."""
    done = CliRunner().invoke(models_group, ["ollama"])
    assert done.exit_code == 2
    assert "onex models add ollama" in done.output
