# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629, ten providers (operator 2026-12-17: Local Provider and OpenAI-compatible are two separate providers).

Local Provider is a server you run, with no key. OpenAI-compatible is any hosted
address that speaks the OpenAI API, with a key.

Failure modes, listed before the code:
  O1 the onex TUI's /config and ``onex models add`` do not both offer the same ten
  O2 OpenAI-compatible reads "Local Provider" anywhere a person reads it, or the two share a name
  O3 the OpenAI-compatible window has no key box, shows the key in clear, shows the local
     examples, or offers a local address form (http://<host>:<port>) for a hosted one
  O4 the window tests the address without the key, or puts the key on the command line
  O5 the Local Provider window asks for a key, or its hint still says a key is optional
  O6 ``onex models add local --key`` still stores a keyed server under Local Provider
  O7 an OpenAI-compatible address with no key is tested or saved
  O8 at 80x24 the second box pushes the Test button off the screen
  O10 ``onex models --help`` names fewer than the ten, or leaves OpenAI-compatible out
  O11 ``onex setup --provider`` takes a provider outside the ten (deepseek, hopscotch) and
      fails only later, or refuses one of the ten
  O9 the stored choice drops the address (``onex models add openai_compatible`` with no
     ``--url``), or carries the key on the command line
  O12 at 140x40 the Local Provider window cuts its hint or an example, or leaves one out

O12 saves its picture as ``local-provider-140x40.svg`` in the run's base folder.
"""

from __future__ import annotations

from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from pydantic import SecretStr
from textual.pilot import Pilot
from textual.widgets import Button, Input, Static

from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers import model_provider_labels as provider_labels
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    ModelTuiSetupChoice,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    screen_text,
    settle,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

#: The ten, by stored id (YES PROVIDERS-10-A).
TEN = {
    "openrouter",
    "openai",
    "anthropic",
    "gemini",
    "glm",
    "reflection",
    "opencode",
    "opencode-go",
    "local",
    "openai_compatible",
}
ADDRESS = "https://models.example.com/v1"
KEY = "sk-test-" + "k" * 24


def _add_choice() -> click.Choice[str]:
    command = models_group.commands["add"]
    (argument,) = [p for p in command.params if p.name == "provider"]
    assert isinstance(argument.type, click.Choice)
    return argument.type


def test_o1_config_and_models_add_offer_the_same_ten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_ENABLE_HOPSCOTCH", raising=False)
    tui = [p.provider for p in cli_tui._offered()]
    cli = list(_add_choice().choices)
    assert len(tui) == len(set(tui)) == 10, tui
    assert set(tui) == TEN
    assert set(cli) == TEN, cli


def test_o2_each_provider_has_its_own_name() -> None:
    labels = provider_labels.MODEL_LABELS
    assert labels["local"] == "Local Provider"
    assert labels["openai_compatible"] == "OpenAI-Compatible"
    offered = [p.label for p in setup_provider_traits().offered()]
    assert len(offered) == len(set(offered)), offered
    help_text = CliRunner().invoke(models_group, ["add", "--help"]).output
    assert "openai_compatible" in help_text
    refused = CliRunner().invoke(models_group, ["add", "deepseek"]).output
    assert "openai_compatible" in refused


async def _window(pilot: Pilot[int], made: cli_tui.OnexTui, provider: str) -> KeyScreen:
    await start(pilot)
    made.push_screen(
        KeyScreen(provider, change=False, runner=made._runner, list_models=None)
    )
    await settle(pilot)
    screen = made.screen
    assert isinstance(screen, KeyScreen)
    return screen


async def test_o3_the_openai_compatible_window_asks_address_and_hidden_key() -> None:
    made, _backend = _app()
    async with made.run_test(size=(140, 40)) as pilot:
        screen = await _window(pilot, made, "openai_compatible")
        address = screen.query_one("#ks-field", Input)
        key = screen.query_one("#ks-key", Input)
        assert not address.password
        assert address.placeholder == "Address, such as https://<provider>/v1"
        assert key.password
        assert not screen.query("#ks-examples")
        assert screen.query_one("#ks-box").border_title == "Add OpenAI-Compatible"


async def test_o4_the_test_sends_the_key_on_stdin_never_on_the_command_line() -> None:
    made, backend = _app()
    async with made.run_test(size=(140, 40)) as pilot:
        screen = await _window(pilot, made, "openai_compatible")
        screen.query_one("#ks-field", Input).value = ADDRESS
        screen.query_one("#ks-key", Input).value = KEY
        await pilot.click("#ks-save")

        def found() -> list[tuple[str, ...]]:
            return [c for c in backend.calls if c[:2] == ("models", "discover")]

        assert await until(pilot, lambda: bool(found()))
        (call,) = found()
        assert call == ("models", "discover", "--url", ADDRESS, "--api-key", "--json")
        at = backend.calls.index(call)
        assert backend.stdins[at] == KEY
        assert all(KEY not in " ".join(c) for c in backend.calls)


async def test_o5_the_local_provider_window_asks_no_key() -> None:
    made, _backend = _app()
    async with made.run_test(size=(140, 40)) as pilot:
        screen = await _window(pilot, made, "local")
        assert not screen.query("#ks-key")
        hint = str(screen.query_one("#ks-hint", Static).render())
        assert "optional" not in hint
        assert "OpenAI-Compatible" in hint


async def test_o12_the_local_provider_window_shows_its_hint_and_examples_whole(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    made, _backend = _app()
    async with made.run_test(size=(140, 40)) as pilot:
        screen = await _window(pilot, made, "local")
        picture = tmp_path_factory.getbasetemp() / "local-provider-140x40.svg"
        picture.write_text(made.export_screenshot(), encoding="utf-8")
        box = screen.query_one("#ks-box").region
        rows = screen_text(made).splitlines()[box.y : box.bottom]
        shown = " ".join(" ".join(r[box.x + 1 : box.right - 1] for r in rows).split())
    assert "Add Local Provider" in shown
    hint = next(
        p.hint for p in setup_provider_traits().offered() if p.provider == "local"
    )
    assert hint
    assert hint in shown, shown
    examples = str(tui_design().words["local_examples"]).strip().splitlines()
    assert len(examples) >= 5, examples
    for example in examples:
        assert " ".join(example.split()) in shown, shown


def test_o6_models_add_local_takes_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    result = CliRunner().invoke(
        models_group,
        ["add", "local", "--url", "http://127.0.0.1:9", "--key", "--model", "m"],
        input="secret\n",
    )
    assert result.exit_code != 0
    assert "--key" in result.output
    assert not list(tmp_path.rglob("*")), "nothing is written"


async def test_o7_an_address_without_a_key_is_not_tested() -> None:
    made, backend = _app()
    async with made.run_test(size=(140, 40)) as pilot:
        screen = await _window(pilot, made, "openai_compatible")
        screen.query_one("#ks-field", Input).value = ADDRESS
        await pilot.click("#ks-save")
        await settle(pilot)
        assert made.screen is screen
        assert not [c for c in backend.calls if c[:2] == ("models", "discover")]
        said = str(screen.query_one("#ks-check", Static).render())
        assert "OpenAI-Compatible" in said
        assert "key" in said


async def test_o8_both_boxes_and_the_test_button_fit_80x24() -> None:
    made, _backend = _app()
    async with made.run_test(size=(80, 24)) as pilot:
        screen = await _window(pilot, made, "openai_compatible")
        for widget in (
            screen.query_one("#ks-field", Input),
            screen.query_one("#ks-key", Input),
            screen.query_one("#ks-save", Button),
        ):
            region = widget.region
            assert region.height > 0, widget
            assert region.bottom <= 24, (widget, region)


def test_o9_the_stored_choice_keeps_the_address_and_not_the_key() -> None:
    choice = ModelTuiSetupChoice(
        provider="openai_compatible",
        url=ADDRESS,
        models=("model-a",),
        key=SecretStr(KEY),
    )
    argv = choice.models_argv()
    assert argv == (
        "models",
        "add",
        "openai_compatible",
        "--url",
        ADDRESS,
        "--model",
        "model-a",
    )
    assert KEY not in " ".join(argv)


LABELS = (
    "OpenRouter",
    "OpenAI",
    "Anthropic",
    "Google Gemini",
    "Z.AI",
    "Reflection AI",
    "OpenCode",
    "OpenCode Go",
    "Local Provider",
    "OpenAI-Compatible",
)


def test_o10_models_help_names_the_ten() -> None:
    shown = " ".join(CliRunner().invoke(models_group, ["--help"]).output.split())
    for label in LABELS:
        assert label in shown, label


@pytest.mark.parametrize("name", ["deepseek", "hopscotch", "302ai"])
def test_o11_setup_refuses_a_provider_outside_the_ten(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.handlers import handler_onex_setup

    monkeypatch.delenv("ONEX_ENABLE_HOPSCOTCH", raising=False)
    assert set(handler_onex_setup.SETUP_PROVIDERS) == TEN
    request = handler_onex_setup.ModelOnexSetupRequest(
        onex_home=tmp_path / ".onex", provider=name
    )
    refused = handler_onex_setup.refused_before_any_step(request)
    assert refused is not None
    said = refused.model_dump_json()
    allowed = ", ".join(handler_onex_setup.SETUP_PROVIDERS)
    assert f"one of: {allowed}" in said
    assert "openai_compatible" in allowed


# O12: ``onex setup --provider`` from the command line, the way a customer runs
# it, took a provider outside the ten: it read the key and tested it against that
# provider's server (live check 2026-12-17 02:57Z, deepseek). The handler's own
# check never ran on that path. The command must refuse before reading a key,
# name the ten, and write nothing.
@pytest.mark.parametrize("named", ["deepseek", "hopscotch", "openai,deepseek"])
def test_o12_setup_command_refuses_outside_the_ten_before_any_key(
    named: str, tmp_path: Path
) -> None:
    from click.testing import CliRunner
    from omnibase_core.cli.cli_commands import cli

    home = tmp_path / "home"
    home.mkdir()
    done = CliRunner().invoke(
        cli,
        [
            "setup",
            "--yes",
            "--no-interactive",
            "--component",
            "delegation",
            "--workspace",
            str(tmp_path / "ws"),
            "--provider",
            named,
            "--model",
            "x",
        ],
        input="test-not-a-key\n",
        env={"HOME": str(home), "OMNIBASE_PATH": None, "ONEX_HOME": None},
    )

    assert done.exit_code != 0, done.output
    said = " ".join(done.output.split())
    assert "is not a provider onex can set up" in said, said
    assert "openai_compatible" in said, said
    assert not (home / ".omninode").exists(), sorted(p.name for p in home.iterdir())
