# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629: a provider key with a line break inside is refused, and shows nowhere.

The HTTP library names a header that it cannot send, with the key in it, in its error
text, and onex wrote that text into its run records. Ways it can go wrong, written before
the repair:

  KL1 a two-line key of one of the providers reaches a run record, a log or the screen
  KL2 ``onex secret set`` saves such a key, and every later task writes it down again
  KL3 another part of onex (the setup, the TUI) hands the key over, not a pipe
  KL4 a key that an older onex saved still shows: on the screen, there also in the
      answer of ``delegate --json``, which Claude Code reads; in a run record; in a table
      of the database beside the key store; in an event file that waits for a broker
  KL5 only one kind of line break is refused, or a letter that no header can carry is not
  KL6 a good key with a line break at its end, as every pipe adds one, is refused
  KL7 the refusal repeats the key, or asks a server before it refuses
  KL8 the ways in that keep the key to themselves today, a named server and the cloud
      key, start to show it

The real onex runs in a made-up home. Every address outside this computer leads to one
stand-in server here, so no request leaves the computer. No key here is a real one.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import pty
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent
from pydantic import SecretStr

from omnimarket.cli import cli_secret
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers import handler_model_keys
from omnimarket.handlers.model_provider_labels import MODEL_LABELS
from omnimarket.handlers.provider_secret_scrubbing import scrub_secrets
from omnimarket.handlers.routing import byok_catalog_providers
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent,
    handler_llm_delegation_call,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from omnimarket.nodes.node_sent_key_removal_compute.container.container_sent_key_removal import (
    SENT_KEY_REMOVAL,
)

#: One case starts up to four onex programs; on a busy computer that is over a minute.
pytestmark = [pytest.mark.unit, pytest.mark.timeout(300)]

_PROVIDERS = (
    "gemini",
    "openrouter",
    "openai",
    "reflection",
    "anthropic",
    "glm",
    "opencode",
    "opencode-go",
    "openai_compatible",
)
_LINES = ("madeup-first-4071aaaaaaaa", "madeup-second-5182bbbbbbbb")
_TWO_LINES = "\n".join(_LINES)
_TASK = ("delegate", "--task-type", "document", "Say ready.")
_TEST = ("models", "test", "openai_compatible")
_REFUSED = "This key has a line break or another character that no API key can have."
_ONEX = "from omnimarket.nodes.node_onex_sign_in_effect.launcher import main; main()"
#: As an older onex did it: the key goes into the store, and nothing looks at it.
_SAVED_BY_AN_OLDER_ONEX = """
import sys
from omnimarket.handlers import handler_model_keys
handler_model_keys.SENT_KEY_REMOVAL.refuse_unusable = lambda key, error: None
handler_model_keys.store_key(
    "llm.anthropic.api_key", sys.stdin.read().strip(), force=True, model_option="own"
)
"""
#: Python reads this file when it starts, in onex and in every program onex starts.
_NEAR_ONLY = """
import socket
from httpcore._backends import sync

_look_up = socket.getaddrinfo
_connect = sync.SyncBackend.connect_tcp


def _near(host, *args, **kwargs):
    if host not in (None, "", "127.0.0.1", "localhost", "::1"):
        raise socket.gaierror("only this computer in a test")
    return _look_up(host, *args, **kwargs)


def _stand_in(self, host, port, *args, **kwargs):
    return _connect(self, "127.0.0.1", {port}, *args, **kwargs)


socket.getaddrinfo = _near
sync.SyncBackend.connect_tcp = _stand_in
sync.SyncStream.start_tls = lambda self, *args, **kwargs: self
"""


class _Computer:
    """A made-up home, the stand-in for every server, and all that onex printed."""

    def __init__(self, folder: Path) -> None:
        self.home = folder / "home"
        self.home.mkdir()
        self.said = ""
        self.events = self.home / "events"
        self.events.mkdir(mode=0o700)
        #: (path, key) of each request that carried a key.
        self.given: list[tuple[str, str]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                key = key or self.headers.get("x-api-key") or ""
                if key:
                    owner.given.append((self.path, key))
                asked = json.loads(body).get("model", "own") if body else "own"
                raw = json.dumps(_answer_to(self.path, asked)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                with contextlib.suppress(OSError):
                    self.wfile.write(raw)

            def log_message(self, *_: object) -> None:
                """Quiet."""

        for verb in ("GET", "POST"):
            setattr(Handler, f"do_{verb}", Handler._answer)
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._http.server_port}"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()
        self._start = folder / "start"
        self._start.mkdir()
        (self._start / "sitecustomize.py").write_text(
            _NEAR_ONLY.replace("{port}", str(self._http.server_port))
        )

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()

    def environment(self, **more: str) -> dict[str, str]:
        kept = ("PATH", "LANG", "PYTHONDONTWRITEBYTECODE")
        shell = {name: os.environ[name] for name in kept if name in os.environ}
        paths = [str(self._start), os.environ.get("PYTHONPATH", "")]
        path = os.pathsep.join(part for part in paths if part)
        return {
            **shell,
            "HOME": str(self.home),
            "PYTHONPATH": path,
            "XDG_RUNTIME_DIR": str(self.events),
            **more,
        }

    def onex(
        self, *args: str, key: str = "", program: str = _ONEX, **more: str
    ) -> tuple[int, str]:
        done = subprocess.run(
            [sys.executable, "-c", program, *args],
            input=key,
            text=True,
            capture_output=True,
            env=self.environment(**more),
            timeout=110,
            check=False,
        )
        output = done.stdout + done.stderr
        self.said += output
        return done.returncode, output

    def shows(self, *parts: str) -> set[str]:
        """Where a part of a key stands: files of this home, and the screen.

        Each line of the key is looked for alone. So it is found whole, and also when a
        program wrote the line break as a backslash and a letter.
        """
        found = {"screen" for part in parts if part in self.said}
        for path in self.home.rglob("*"):
            if path.is_file():
                raw = path.read_bytes()
                if any(part.encode() in raw for part in parts):
                    found.add(str(path.relative_to(self.home)))
        return found

    def records(self) -> list[Path]:
        return list((self.home / ".onex_state").rglob("receipt.json"))

    def tables(self) -> dict[str, str]:
        """The text of each table of onex's database, without the key store itself."""
        (path,) = self.home.rglob("delegation.sqlite")
        with contextlib.closing(sqlite3.connect(path)) as database:
            named = database.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
            return {
                name: str(database.execute(f'SELECT * FROM "{name}"').fetchall())
                for (name,) in named.fetchall()
                if name != "local_inference_credentials"
            }


def _answer_to(path: str, model: str) -> dict[str, object]:
    if path.endswith("/models"):
        return {"object": "list", "data": [{"id": "own"}]}
    if path.endswith("/messages"):
        return {
            "id": "x",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": "ready"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 3, "output_tokens": 1},
        }
    message = {"role": "assistant", "content": "ready"}
    return {
        "id": "x",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    }


@pytest.fixture
def computer(tmp_path: Path) -> Iterator[_Computer]:
    one = _Computer(tmp_path)
    yield one
    one.close()


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_a_two_line_key_is_refused_and_stands_nowhere(
    provider: str, computer: _Computer
) -> None:
    """KL1, KL2, KL7: ``models add`` and ``secret set``, for each provider with a key."""
    url = ("--url", computer.url) if provider == "openai_compatible" else ()
    plan = ("--plan", "general_api") if provider == "glm" else ()
    ways = [("models", "add", provider, *url, "--model", "own", "--verbose")]
    if not url:  # that provider's key is saved with its address, by models add alone
        ways.append(
            ("secret", "set", f"llm.{provider}.api_key", *plan, "--model", "own")
        )
    for way in ways:
        code, output = computer.onex(*way, key=_TWO_LINES + "\n")
        assert code == 1, output
        assert _REFUSED in " ".join(output.split()), output
        # the last thing onex would say before it gives the key to the HTTP library
        assert "Trying your key" not in output
        assert "Checking that" not in output
    assert not computer.shows(*_LINES)
    assert not computer.given


def test_a_two_line_key_is_not_used_to_look_up_a_default_model(
    computer: _Computer,
) -> None:
    """KL7."""
    code, output = computer.onex("models", "default-model", "openai", key=_TWO_LINES)
    assert code == 1, output
    assert _REFUSED in " ".join(output.split()), output
    assert not computer.shows(*_LINES)


def test_a_good_key_with_a_line_break_at_its_end_works(computer: _Computer) -> None:
    """KL6. It also proves the test itself: records are written, the server is asked."""
    code, output = computer.onex(
        *("models", "add", "openai_compatible", "--url", computer.url),
        *("--model", "own"),
        key=f"  {_LINES[0]}\r\n",
    )
    assert code == 0, output
    assert computer.onex(*_TASK)[0] == 0
    assert {key for _, key in computer.given} == {_LINES[0]}
    assert computer.records()
    held = computer.shows(_LINES[0])
    assert len(held) == 1, held  # the key store, and nothing beside it
    assert "screen" not in held


def _stays_in_the_store(computer: _Computer, way: tuple[str, ...]) -> None:
    """It fails as before; the run record says why, and the key is in none."""
    store = computer.shows(*_LINES)
    assert len(store) == 1, store
    before = len(computer.records())
    code, output = computer.onex(*way)
    assert code == 1, output
    assert computer.shows(*_LINES) == store
    why = "no API key can have"  # so the run came as far as the key
    told = [why in record.read_text() for record in computer.records()]
    assert (len(told) - before, told.count(True)) == (1, 1)
    assert any(why in path.read_text() for path in computer.events.rglob("*.json"))
    tables = computer.tables()
    assert why in tables["delegation_events"]
    assert not [name for name, text in tables.items() for x in _LINES if x in text]


@pytest.mark.parametrize(
    "way",
    [
        (*_TASK, "--json"),
        (*_TASK, "--verbose"),
        (*_TEST, "--verbose"),
        (*_TEST, "--json"),
    ],
    ids=["task-json", "task-verbose", "test-verbose", "test-json"],
)
def test_a_key_that_an_older_onex_saved_shows_nowhere(
    way: tuple[str, ...], computer: _Computer
) -> None:
    """KL4: on the screen, in a record, an event or a table, for each way to use it."""
    server = ("models", "add", "openai_compatible", "--url", computer.url)
    assert computer.onex(*server, "--model", "own", key="madeup-good-key")[0] == 0
    (path,) = computer.home.rglob("delegation.sqlite")
    with contextlib.closing(sqlite3.connect(path)) as database, database:
        database.execute(
            "UPDATE local_inference_credentials SET secret_value = ?", (_TWO_LINES,)
        )
    computer.given.clear()
    _stays_in_the_store(computer, way)
    assert computer.onex("models", "list")[0] == 0
    assert len(computer.shows(*_LINES)) == 1
    assert not computer.given


@pytest.mark.parametrize("words", ["--json", "--verbose"])
def test_a_saved_key_of_anthropics_own_protocol_shows_nowhere(
    words: str, computer: _Computer
) -> None:
    """KL4: that protocol has its own header for the key."""
    code, output = computer.onex(key=_TWO_LINES, program=_SAVED_BY_AN_OLDER_ONEX)
    assert code == 0, output
    _stays_in_the_store(computer, (*_TASK, words))
    assert not computer.given


@pytest.mark.parametrize("provider", _PROVIDERS)
def test_neither_place_that_sends_a_task_gives_it_to_the_library(
    provider: str,
    computer: _Computer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """KL4: each of the two builds its own header. The library also writes a log."""
    ref = f"cred_localinstall_{provider}_made_up"  # as onex names a person's own key
    saved = SecretStr(_TWO_LINES)
    monkeypatch.setattr(handler_inference_intent, "resolve_api_key", lambda _: saved)
    monkeypatch.setattr(
        handler_llm_delegation_call,
        "resolve_api_key_with_source_loop_safe",
        lambda *_, **__: (saved, None),
    )
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    path = "messages" if "messages" in str(backend.endpoint_url) else "chat/completions"
    caplog.set_level(logging.DEBUG)
    one = handler_inference_intent.HandlerInferenceIntent().handle(
        ModelInferenceIntent(
            base_url=f"{computer.url}/v1/{path}",
            model="own",
            system_prompt="s",
            prompt="p",
            max_tokens=8,
            correlation_id=uuid4(),
            api_key_ref=ref,
        )
    )
    two = handler_llm_delegation_call.HandlerLlmDelegationCall().handle(
        ModelLlmDelegationCallRequest(
            request_id=str(uuid4()),
            correlation_id=str(uuid4()),
            causation_id=str(uuid4()),
            model_id="own",
            endpoint_ref=f"{computer.url}/v1/{path}",
            prompt="p",
            prompt_hash="0" * 64,
            timeout_seconds=5,
            model_tier="cloud",
            provider=provider,
            pricing_manifest_version="pm-1",
            secret_ref=ref,
            inference_protocol=backend.inference_protocol,
        )
    )
    assert isinstance(two, ModelLlmDelegationCallResult)
    for result in (one, two):
        assert "no API key can have" in str(result.error_message), result
        assert ref in str(result.error_message)
    said = f"{one!r}{two!r}{caplog.text}"
    assert not [line for line in _LINES if line in said]
    assert not computer.given


@pytest.mark.parametrize(
    "break_",
    ["\n", "\r\n", "\r", "\x0b", "\x00"],
    ids=["LF", "CRLF", "CR", "VT", "NUL"],
)
def test_the_error_text_of_the_http_library_loses_the_whole_key(break_: str) -> None:
    """KL4, KL5: as Python and as JSON write it, also as JSON in JSON."""
    key = break_.join(_LINES)
    said = f"Illegal header value {f'Bearer {key}'.encode()!r}"
    for text in (said, json.dumps(said), json.dumps(json.dumps(said)), json.dumps(key)):
        left = scrub_secrets(text, (key,))
        assert not [line for line in _LINES if line in left], left
    assert "Illegal header value" in scrub_secrets(said, (key,))


@pytest.mark.parametrize(
    "sign",
    ["\n", "\r", "\r\n", "\t", "\x00", "\x1b", "\x7f", "\u2028", "\u00fc"],
    ids=["LF", "CR", "CRLF", "TAB", "NUL", "ESC", "DEL", "LS", "umlaut"],
)
def test_the_function_that_saves_a_key_refuses_the_same_keys(
    sign: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """KL3, KL5, KL7: ``add_key`` stores for the setup; two models are looked up first."""
    monkeypatch.setenv("HOME", str(tmp_path))
    looked_up: list[str] = []

    def look_up(provider: str, *_: object) -> str:
        looked_up.append(provider)
        return "own"

    monkeypatch.setattr(handler_model_keys, "check_chosen_model", look_up)
    for key in (sign.join(_LINES), _LINES[0] + sign):
        with pytest.raises(handler_model_keys.ModelKeyRefusedError) as refused:
            handler_model_keys.add_key("openai", key, ("own", "two"))
        assert str(refused.value).startswith(_REFUSED)
        assert not [line for line in _LINES if line in repr(refused.value)]
    assert not looked_up
    assert not list(tmp_path.rglob("*.sqlite"))


def test_another_secret_may_have_many_lines(computer: _Computer) -> None:
    """KL6: a certificate is no provider key; it is stored whole."""
    code, output = computer.onex("secret", "set", "my.own.certificate", key=_TWO_LINES)
    assert code == 0, output
    (path,) = computer.home.rglob("delegation.sqlite")
    with contextlib.closing(sqlite3.connect(path)) as store:
        rows = store.execute("SELECT * FROM local_inference_credentials").fetchall()
    assert any(_TWO_LINES in row for row in rows)


def test_the_error_text_loses_a_key_with_a_blank_at_its_end(
    computer: _Computer,
) -> None:
    """KL4: such a saved key goes out unchanged, and the library refuses it."""
    key = f"{_LINES[0]} "
    SENT_KEY_REMOVAL.require_sendable(key, "my.ref")
    with pytest.raises(httpx.LocalProtocolError) as refused:
        httpx.get(computer.url, headers={"Authorization": f"Bearer {key}"})
    said = str(refused.value)
    assert _LINES[0] in said
    assert _LINES[0] not in scrub_secrets(said, (key,))


@pytest.mark.parametrize("key", ["sk-proj-Aa0_-", "AQ.x-y_z", "a/b+c=", "two words"])
def test_every_sign_that_a_header_takes_stays_allowed(key: str) -> None:
    """KL6."""
    SENT_KEY_REMOVAL.refuse_unusable(key, ValueError)


@pytest.mark.parametrize(
    ("provider", "options", "shown"),
    [
        ("openai", (), "(model: own)"),
        ("glm", ("--plan", "general_api"), "(plan: general_api, model: own)"),
    ],
)
def test_the_receipt_of_a_saved_key_names_its_plan_and_model(
    provider: str, options: tuple[str, ...], shown: str, computer: _Computer
) -> None:
    """KL6: as before this change."""
    ref = f"llm.{provider}.api_key"
    way = ("secret", "set", ref, *options, "--model", "own")
    code, output = computer.onex(*way, key="madeup-good")
    assert code == 0, output
    assert f"Registered it as your {provider} route key {shown}: cred_" in output


@pytest.mark.parametrize(
    ("provider", "page"),
    [
        ("openai", "https://platform.openai.com/api-keys"),
        ("openai_compatible", "the endpoint's own key page"),
    ],
)
def test_the_question_for_a_key_names_its_page_and_cuts_the_ends(
    provider: str, page: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KL6: as before this change."""
    asked: list[str] = []

    def typed(question: str) -> str:
        asked.append(question)
        return " madeup-typed\t"

    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli_secret, "getpass", typed)
    assert cli_secret._read_model_key(provider) == "madeup-typed"
    label = MODEL_LABELS[provider]
    assert asked == [f"Paste your {label} API key ({page}; input is hidden): "]


def test_a_refused_default_model_is_one_plain_line(computer: _Computer) -> None:
    """KL6: as before this change."""
    way = ("models", "default-model", "openai_compatible")
    code, output = computer.onex(*way, key="madeup-good")
    assert code == 1, output
    assert output.startswith("OpenAI-Compatible has no model list"), output


@pytest.mark.parametrize(
    ("usable", "refused"),
    [
        ((), False),
        (("openai",), True),
        (("gemini",), False),
        (("gemini", "openai"), False),
    ],
)
def test_only_the_last_usable_provider_is_kept(
    usable: tuple[str, ...], refused: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KL6: as before this change."""
    rows = tuple(SimpleNamespace(provider=name) for name in ("openai", "gemini"))
    monkeypatch.setattr(handler_model_keys, "list_providers", lambda: rows)
    monkeypatch.setattr(
        byok_catalog_providers, "usable", lambda row: row.provider in usable
    )
    if refused:
        with pytest.raises(handler_model_keys.LastUsableModelRefusedError):
            handler_model_keys.refuse_last_usable("openai")
    else:
        handler_model_keys.refuse_last_usable("openai")


def test_a_key_typed_at_a_terminal_is_refused_the_same_way(
    computer: _Computer,
) -> None:
    """KL5: a terminal hands over one line, so the sign here is a letter."""
    ours, theirs = pty.openpty()
    typed = "\u00fc".join(_LINES)
    with subprocess.Popen(
        [sys.executable, "-c", _ONEX, "models", "add", "openai", "--model", "own"],
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        env=computer.environment(LANG="C.UTF-8"),
        start_new_session=True,  # no other terminal than this one
    ) as adding:
        os.close(theirs)
        said = b""
        with contextlib.suppress(OSError):  # the end of a terminal is an error on Linux
            while more := os.read(ours, 4096):
                said += more
                if b"input is hidden" in said and typed:
                    os.write(ours, typed.encode() + b"\n")
                    typed = ""
        assert adding.wait(60) == 1, said
    os.close(ours)
    computer.said += said.decode()
    assert _REFUSED in " ".join(computer.said.split()), computer.said
    assert not computer.shows(*_LINES)
    assert not computer.given


def test_a_named_server_and_the_cloud_keep_a_two_line_key_to_themselves(
    computer: _Computer,
) -> None:
    """KL8: these ways in have their own words; the key stands nowhere there either."""
    server = ("--url", computer.url, "--api-key")
    cloud = ("--api-key-stdin", "--base-url", computer.url)
    for way in (
        ("models", "connect", "mine", *server, "--model", "own", "--yes"),
        ("models", "discover", *server, "--json"),
        ("cloud", "login", *cloud),
    ):
        code, output = computer.onex(*way, key=_TWO_LINES)
        assert code == 1, output
    assert not computer.shows(*_LINES)
    assert not computer.given
