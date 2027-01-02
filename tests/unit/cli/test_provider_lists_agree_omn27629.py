# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC16: one provider list in the onex CLI and the onex TUI.

Failure modes each test catches (found live on onex 0.0.5.dev1216, 2026-12-16):

* L1 ``onex models add`` accepts a provider the TUI's /config does not offer
  (it took hopscotch and any of ~250 models.dev ids, such as deepseek), or the TUI
  offers one the CLI refuses: the two lists drift.
* L2 a hosted provider onex offers has no route in the cloud's catalogue, so a key
  saved for the cloud could never be used there, or a retired route returns.
* L3 removing a provider from ``add`` also strands a key already saved under it:
  ``onex models test deepseek`` or ``remove deepseek`` stop accepting the name.
* L4 the refusal names no provider to use instead, or still offers models.dev.
* L5 ``openai_compatible`` (OpenAI-compatible, its own provider since 2026-12-17) or
  ``zai`` stops being accepted.
* L6 a keyed server on a tailnet or LAN address gets the hosted 60 s test bound
  instead of the near 300 s one. (Tailnet addresses cannot be written in this
  public repository: they are taken from Python's own table, RFC 6598.)
* L7 the old name "Local Model" is left where a user reads it, the help of every
  ``onex models`` command too (``onex models only --help`` had it until 2026-12-31).
* L8 ``onex models add local`` without ``--model`` refuses instead of listing the
  server's models, or a script is left waiting at a prompt.
* L9 ``onex models list`` names a provider twice (both ``local`` and the keyed
  ``openai_compatible`` read "Local Provider") or leaves one of the nine out
  (OpenCode and OpenCode Go were shown only once a key was stored), or hides a
  keyed Local Provider that has been set up.
  L10 ``onex models add local --url`` with no --model in a script shows the
      server's own models and asks for --model, instead of waiting on a prompt.
  L11 a server that does not answer its model list is refused, with nothing
      stored and no prompt.
  L12 a --url that is not http(s) with a host is refused in words, never a traceback.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address
from pathlib import Path

import click
import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli import cli_secret
from omnimarket.handlers import model_provider_labels as provider_labels
from omnimarket.nodes.node_model_setup_effect.cli_model_group import models_group
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    model_test_bound,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[3] / "src" / "omnimarket"
_CLOUD_ROUTES = _SRC / "configs" / "byok_provider_backends.v1.yaml"
_SETUP = _SRC / "nodes" / "node_onex_setup_effect"
#: The ten the operator chose (OMN-27629 AC16 on 2026-12-16, then YES PROVIDERS-10-A
#: on 2026-12-17 added OpenAI-compatible as its own provider), by stored id.
_TEN = {
    "openrouter",
    "openai",
    "gemini",
    "anthropic",
    "reflection",
    "glm",
    "opencode",
    "opencode-go",
    "local",
    "openai_compatible",
}


def _add_choice() -> click.Choice[str]:
    """The PROVIDER argument type of ``onex models add``."""
    command = models_group.commands["add"]
    (argument,) = [p for p in command.params if p.name == "provider"]
    assert isinstance(argument.type, click.Choice)
    return argument.type


def _converts(choice: click.ParamType, name: str) -> bool:
    try:
        choice.convert(name, None, None)
    except click.BadParameter:
        return False
    return True


@pytest.mark.parametrize("switch", [None, "1"])
def test_provider_lists_agree_cli_add_and_tui_config_offer_the_same_ten(
    monkeypatch: pytest.MonkeyPatch,
    switch: str | None,
) -> None:
    """L1: even an old environment cannot restore a removed provider."""
    if switch is None:
        monkeypatch.delenv("ONEX_ENABLE_HOPSCOTCH", raising=False)
    else:
        monkeypatch.setenv("ONEX_ENABLE_HOPSCOTCH", switch)
    tui = [p.provider for p in cli_tui._offered()]
    assert len(tui) == len(_TEN)
    assert set(tui) == _TEN
    assert list(_add_choice().choices) == tui


def test_provider_lists_agree_every_hosted_provider_has_a_cloud_route() -> None:
    """L2: the explicit plans and model explorer agree with hosted setup."""
    from omnimarket.handlers.model_catalog import catalog_config
    from omnimarket.handlers.routing.byok_provider_backends import byok_routable_plans

    traits = setup_provider_traits()
    hosted = _TEN - {"local", "openai_compatible"}
    assert {
        p.provider for p in traits.picker if not traits.needs_url(p.provider)
    } == hosted
    routes = yaml.safe_load(_CLOUD_ROUTES.read_text(encoding="utf-8"))["providers"]
    assert {row["provider"] for row in routes} == hosted | {"openai_compatible"}
    assert set(catalog_config()["provider_ids"]) == hosted
    assert all(byok_routable_plans(provider) for provider in hosted)


def test_provider_lists_agree_fresh_json_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh JSON list must not omit OpenCode or advertise a retired key."""
    monkeypatch.setenv("HOME", str(tmp_path))
    result = CliRunner().invoke(models_group, ["list", "--json"])
    assert result.exit_code == 0, result.exception
    rows = [json.loads(line)["provider"] for line in result.output.splitlines()]
    assert len(rows) == len(_TEN)
    assert set(rows) == _TEN


def test_saved_hopscotch_key_remains_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L3: the real status reader must still deserialize a previously saved key."""
    from omnimarket.inference import local_byok_credential_adapter as store

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(
        store, "default_evidence_db_path", lambda: tmp_path / "saved.sqlite"
    )
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(tmp_path / "overlay.yaml"))
    credentials = store.LocalByokCredentialStore()
    declared = "llm.hopscotch.api_key"
    asyncio.run(credentials.set_secret(declared, "fixture-only"))
    ref = store.register_local_byok_credential(
        "hopscotch", "fixture-only", models=("saved/model",)
    )
    assert asyncio.run(credentials.get_secret(ref)) == "fixture-only"
    result = CliRunner().invoke(models_group, ["list", "--json"])
    assert result.exit_code == 0, result.exception
    rows = [json.loads(line) for line in result.output.splitlines()]
    saved = [row for row in rows if row["provider"] == "hopscotch"]
    assert len(saved) == 1
    assert saved[0]["set_up"]
    assert saved[0]["models"] == ["saved/model"]
    assert "fixture-only" not in result.output
    result = CliRunner().invoke(models_group, ["list"])
    assert result.exit_code == 0, result.exception
    assert "Hopscotch" in result.output
    assert "saved/model" in result.output
    assert "no longer" in result.output
    assert not _converts(_add_choice(), "hopscotch")
    # Saved metadata must not put a retired provider back in the routing order.
    store.register_local_byok_credential(
        "openai", "fixture-only", models=("live/model",)
    )
    ladder = CliRunner().invoke(models_group, ["list", "--ladder", "--json"])
    assert ladder.exit_code == 0, ladder.exception
    assert [json.loads(line)["provider"] for line in ladder.output.splitlines()] == [
        "openai"
    ]
    removed = CliRunner().invoke(models_group, ["remove", "hopscotch"])
    assert removed.exit_code == 0, removed.exception
    assert asyncio.run(credentials.get_secret(declared)) is None
    assert asyncio.run(credentials.get_secret(ref)) is None


@pytest.mark.parametrize("name", ["hopscotch", "deepseek", "302ai", "mistral"])
def test_add_refuses_a_provider_outside_the_ten_and_names_the_ten(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L1, L4: hopscotch and models.dev ids are refused, naming what to use."""
    monkeypatch.delenv("ONEX_ENABLE_HOPSCOTCH", raising=False)
    result = CliRunner().invoke(models_group, ["add", name])
    assert result.exit_code != 0
    assert f"'{name}' is not a provider onex can add" in result.output
    for shown in ("openrouter", "openai", "gemini", "anthropic", "reflection", "zai"):
        assert shown in result.output
    for shown in ("opencode", "opencode-go", "local", "openai_compatible"):
        assert shown in result.output
    assert "models.dev" not in result.output
    assert "deepseek" not in result.output.replace(f"'{name}'", "")


@pytest.mark.parametrize("name", ["openai_compatible", "zai", "glm", "local"])
def test_add_still_accepts_the_kept_ids_and_aliases(name: str) -> None:
    """L5: OpenAI-compatible's id and Z.AI's alias still add."""
    assert _converts(_add_choice(), name)


@pytest.mark.parametrize("command", ["test", "remove"])
def test_a_saved_models_dev_key_is_still_named_by_the_other_commands(
    command: str,
) -> None:
    """L3: only ``add`` narrows; a key saved under deepseek can still be tested
    and removed."""
    target = models_group.commands[command]
    (argument,) = [p for p in target.params if p.name == "provider"]
    assert _converts(argument.type, "deepseek")
    assert not _converts(_add_choice(), "deepseek")


#: The addresses a tailnet gives its computers (shared, not private, so ``is_private``
#: says no to them) lie between these two, which stay hosted.
_BELOW, _ABOVE = IPv4Address("100.63.255.255"), IPv4Address("100.128.0.0")


@pytest.mark.parametrize(
    ("url", "bound"),
    [
        (f"http://{_BELOW + 1}:8000", 300),
        (f"http://{_BELOW + (int(_ABOVE) - int(_BELOW)) // 3}:8000/v1", 300),
        (f"http://{_ABOVE - 1}:8000", 300),
        ("http://my-pc.ts.net:8000", 300),
        ("http://[::1]:8000", 300),
        # controls: just outside the shared address space, and a public name,
        # stay hosted
        (f"http://{_BELOW}:8000", 60),
        (f"http://{_ABOVE}:8000", 60),
        ("https://ts.net.example.com/v1", 60),
    ],
)
def test_a_keyed_server_on_a_tailnet_gets_the_near_test_bound(
    url: str, bound: int
) -> None:
    """L6: a tailnet address is near, as a LAN address is."""
    assert model_test_bound("openai_compatible", url) == bound


def test_local_provider_is_the_name_users_read() -> None:
    """L7: the label, its hint and every TUI string say Local Provider; the keyed
    server is OpenAI-compatible, its own provider (2026-12-17)."""
    labels = provider_labels.MODEL_LABELS
    assert labels["local"] == "Local Provider"
    assert labels["openai_compatible"] == "OpenAI-Compatible"
    (local,) = [p for p in setup_provider_traits().picker if p.provider == "local"]
    assert local.label == "Local Provider"
    assert local.hint == (
        "Any server that speaks the OpenAI API, on this computer, your network "
        "or your tailnet. No key needed; for a server that needs one, choose "
        "OpenAI-Compatible."
    )
    for name in ("tui_design.yaml", "setup_provider_traits.yaml"):
        values = json.dumps(yaml.safe_load((_SETUP / name).read_text(encoding="utf-8")))
        assert "Local Model" not in values, name
    help_text = CliRunner().invoke(models_group, ["add", "--help"]).output
    assert "Local Provider" in help_text


def _help_of_every_command(
    command: click.Command, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], str]]:
    shown = CliRunner().invoke(models_group, [*path, "--help"])
    assert shown.exit_code == 0, (path, shown.output)
    # One line, as the screen's width can break the name in two.
    yield path, " ".join(shown.output.split())
    if isinstance(command, click.Group):
        for name, child in command.commands.items():
            yield from _help_of_every_command(child, (*path, name))


def test_no_help_of_onex_models_says_local_model() -> None:
    """L7: Local Provider is the name in the help of every ``onex models`` command."""
    helps = dict(_help_of_every_command(models_group))
    # The walk finds the commands, those that a node adds (discover) too.
    assert {(), ("add",), ("only",), ("discover",)} <= set(helps)
    assert [path for path, text in helps.items() if "Local Model" in text] == []
    assert "Local Provider" in helps[("only",)]


class _Models(BaseHTTPRequestHandler):
    models: tuple[str, ...] = ("served-model-a", "served-model-b")

    def do_GET(self) -> None:
        if self.path.rstrip("/") != "/v1/models":
            self.send_error(404)
            return
        body = json.dumps(
            {"object": "list", "data": [{"id": m} for m in self.models]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: object) -> None:
        return


@pytest.fixture
def server() -> Iterator[str]:
    httpd = HTTPServer(("127.0.0.1", 0), _Models)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()


def test_add_local_without_model_in_a_script_lists_the_servers_models(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L8: no terminal, so nothing waits: the models are listed and --model asked for."""
    called: list[object] = []
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: False)
    monkeypatch.setattr(cli_secret, "add_local_model", lambda *a: called.append(a))
    result = CliRunner().invoke(models_group, ["add", "local", "--url", server])
    assert result.exit_code != 0
    assert "served-model-a" in result.output
    assert "served-model-b" in result.output
    assert "--model" in result.output
    assert not called


def test_add_local_without_model_at_a_terminal_lets_the_person_pick(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L8: at a terminal the person picks by number, and that model is added."""
    called: list[tuple[object, ...]] = []
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli_secret, "add_local_model", lambda *a: called.append(a))
    result = CliRunner().invoke(
        models_group, ["add", "local", "--url", server], input="2\n"
    )
    assert result.exit_code == 0, result.output
    assert len(called) == 1
    _handler, models, url, *_rest = called[0]
    assert tuple(models) == ("served-model-b",)
    assert url == server


def test_add_local_without_model_says_plainly_when_the_server_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L8: an address that does not answer gets one plain line, nothing is added."""
    called: list[object] = []
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(cli_secret, "add_local_model", lambda *a: called.append(a))
    result = CliRunner().invoke(
        models_group, ["add", "local", "--url", "http://127.0.0.1:9"]
    )
    assert result.exit_code != 0
    assert "could not read models from this address" in result.output
    assert "Traceback" not in result.output
    assert not called


_LIST_CHILD = """
import sys
from click.testing import CliRunner
from omnimarket.cli.cli_secret import models_group
done = CliRunner().invoke(models_group, ["list"])
sys.stdout.write(done.output)
sys.exit(done.exit_code)
"""


def test_models_list_names_each_of_the_ten_once_on_a_fresh_home(
    tmp_path: Path,
) -> None:
    """L9: a fresh home lists the ten /config offers, each once, as not set up."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["HOME"] = str(tmp_path)
    env.pop("ONEX_ENABLE_HOPSCOTCH", None)
    done = subprocess.run(
        [sys.executable, "-c", _LIST_CHILD],
        capture_output=True,
        text=True,
        env=env,
        timeout=200,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    rows = [line for line in done.stdout.splitlines() if line.strip()]
    assert all(line.endswith("not set up") for line in rows), done.stdout
    shown = sorted(line.removesuffix("not set up").strip() for line in rows)
    expected = sorted(p.label for p in setup_provider_traits().offered())
    assert len(expected) == 10, "positive control: /config offers ten"
    assert shown == expected, done.stdout


def test_models_list_shows_a_keyed_server_as_openai_compatible_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L9: a keyed server saved earlier (stored as openai_compatible) shows once,
    as OpenAI-compatible, beside Local Provider: each name once."""
    from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
        ModelModelStatus,
    )

    rows = (
        ModelModelStatus(provider="local", set_up=False),
        ModelModelStatus(provider="openai_compatible", set_up=True),
    )
    monkeypatch.setattr(
        "omnimarket.nodes.node_cloud_provider_sync_effect.handlers."
        "handler_cloud_provider_sync.listed_here",
        lambda _as_json: rows,
    )
    result = CliRunner().invoke(models_group, ["list"])
    assert result.exit_code == 0, result.output
    keyed = [r for r in result.output.splitlines() if r.startswith("OpenAI-Compatible")]
    local = [r for r in result.output.splitlines() if r.startswith("Local Provider")]
    assert len(keyed) == 1, result.output
    assert "set up, not tested yet" in keyed[0], result.output
    assert len(local) == 1, result.output
    assert local[0].endswith("not set up"), result.output


def _served(monkeypatch: pytest.MonkeyPatch, answer: object) -> list[str]:
    from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup

    asked: list[str] = []

    def get_models_json(*, url: str, timeout_seconds: float, **_: object) -> object:
        asked.append(url)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(handler_model_setup, "get_models_json", get_models_json)
    return asked


def test_local_without_a_model_in_a_script_names_the_servers_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """L10."""
    monkeypatch.setenv("HOME", str(tmp_path))
    asked = _served(
        monkeypatch,
        {"data": [{"id": "listed-model-a"}, {"id": "listed-model-b"}, {"x": 1}]},
    )
    result = CliRunner().invoke(
        models_group, ["add", "local", "--url", "http://192.0.2.7:8000/v1"]
    )
    assert result.exit_code != 0, result.output
    assert asked == ["http://192.0.2.7:8000/v1/models"]
    assert "listed-model-a" in result.output, result.output
    assert "listed-model-b" in result.output, result.output
    assert "--model" in result.output, result.output


def test_a_server_that_lists_nothing_readable_is_refused_without_a_prompt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """L11."""
    monkeypatch.setenv("HOME", str(tmp_path))
    asked = _served(monkeypatch, ConnectionError("refused"))
    result = CliRunner().invoke(
        models_group, ["add", "local", "--url", "http://192.0.2.7:8000"]
    )
    assert result.exit_code != 0, result.output
    assert asked == ["http://192.0.2.7:8000/v1/models"]
    assert "1." not in result.output, result.output  # no numbered pick was shown


def test_a_url_that_is_not_http_is_refused_in_words(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """L12."""
    monkeypatch.setenv("HOME", str(tmp_path))
    asked = _served(monkeypatch, {"data": []})
    result = CliRunner().invoke(models_group, ["add", "local", "--url", "ftp://x"])
    assert result.exit_code != 0, result.output
    assert asked == []
    assert isinstance(result.exception, SystemExit), repr(result.exception)
