# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/config adds any number of local model servers, not only the first.

Failure modes:
  L1  with one local server set up, Local Model has left the add list, so a
      second server cannot be added.
  L2  picking Local Model again offers the first server's address, so the
      second is never asked for.
  L3  two servers added before one save: the first's models are stored under
      the second's address.
  L4  after a save the address just stored is still in the box.
  L5  a hosted provider with a key comes back into the add list (control).
  L6  "Add models" on a local server no longer offers that server (control).
"""

from __future__ import annotations

import json

import pytest
from textual.widgets import Button, Input

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, SetupScreen
from tests.unit.nodes.node_onex_setup_effect.test_config_your_providers import (
    _addable,
    _mine,
    _open_mine,
    _runner,
    _settle,
)
from tests.unit.nodes.node_onex_setup_effect.test_config_your_providers import (
    _config as _open_config,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _status,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_ONE = "http://one.test:8000"
_TWO = "http://two.test:8000"
_THREE = "http://three.test:8000"


def _stored_one() -> str:
    return json.dumps(
        {
            "provider": "local",
            "set_up": True,
            "models": ["model-one"],
            "tried_first": False,
            "first_model": None,
            "last_test": None,
            "local_models": [
                {"model": "model-one", "base_url": _ONE, "backend_id": "local-url"}
            ],
        }
    )


class _Servers(_Runner):
    """Each server lists one model, named after its own address."""

    async def capture(self, argv, stdin=None):  # type: ignore[no-untyped-def]
        if argv[:2] == ("models", "discover"):
            name = argv[argv.index("--url") + 1].split("//")[1].split(".")[0]
            self.calls.append(argv)
            return 0, json.dumps({"models": [f"model-{name}"]}), ""
        return await super().capture(argv, stdin)


def _servers() -> _Servers:
    return _Servers(
        [],
        by_command={
            ("models", "list"): _stored_one(),
            ("models", "connections"): json.dumps(
                {"status": "ready", "connections": []}
            ),
        },
    )


def _app(runner: _Runner) -> OnexTui:
    return OnexTui(
        root=_root, runner=runner, load_status=_status, read_server=lambda *_a: {}
    )


async def _config(pilot, app) -> SetupScreen:
    """/config, once it has read what is set up: a busy machine reads it later."""
    screen = await _open_config(pilot, app)
    for _ in range(200):
        if _mine(screen):
            break
        await pilot.pause(0.05)
    await _settle(pilot)
    return screen


async def _pick_local(pilot, screen: SetupScreen) -> Input:
    choice = screen.query_one("#provider")
    if choice.value == "local":
        choice.value = "openai"
        await _settle(pilot)
    choice.value = "local"
    await _settle(pilot)
    return screen.query_one("#url", Input)


async def _add(pilot, screen: SetupScreen, url: str) -> None:
    field = screen.query_one("#url", Input)
    field.value = url
    await _settle(pilot)
    field.focus()
    await pilot.press("enter")
    name = f"model-{url.split('//')[1].split('.')[0]}"
    table = screen.query_one("#found")
    for _ in range(100):
        if [e.model_id for e in table.entries] == [name]:
            break
        await pilot.pause(0.05)
    assert [e.model_id for e in table.entries] == [name]
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import entry_key

    table.set_ticked((entry_key(table.entries[0]),))
    await _settle(pilot)


async def test_local_model_stays_addable_with_one_set_up() -> None:
    """L1."""
    app = _app(_servers())
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _config(pilot, app)
        assert _mine(screen) == ["local"]
        assert screen.query_one("#provider").value != "local"
        assert "local" in _addable(screen)


async def test_picking_local_model_again_asks_for_a_new_address() -> None:
    """L2."""
    app = _app(_servers())
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _config(pilot, app)
        assert (await _pick_local(pilot, screen)).value == ""


async def test_after_add_models_picking_local_again_asks_for_a_new_address() -> None:
    """L2, coming from the first server's own panel."""
    app = _app(_servers())
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _config(pilot, app)
        await _open_mine(pilot, screen)
        screen.query_one("#d-add", Button).press()
        await _settle(pilot)
        assert (await _pick_local(pilot, screen)).value == ""


async def test_two_servers_added_before_one_save_keep_their_own_models() -> None:
    """L3 and L4."""
    runner = _servers()
    app = _app(runner)
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _config(pilot, app)
        await _pick_local(pilot, screen)
        await _add(pilot, screen, _TWO)
        assert screen._add_current()
        await _add(pilot, screen, _THREE)
        screen.action_save()
        for _ in range(100):
            adds = [c for c in runner.calls if c[:3] == ("models", "add", "local")]
            if len(adds) == 2:
                break
            await pilot.pause(0.05)
        await _settle(pilot, 20)
        stored = {
            c[c.index("--url") + 1]: [
                c[i + 1] for i, part in enumerate(c) if part == "--model"
            ]
            for c in adds
        }
        assert stored == {_TWO: ["model-two"], _THREE: ["model-three"]}
        assert screen.query_one("#url", Input).value == ""


async def test_control_a_hosted_provider_set_up_is_still_not_offered_again() -> None:
    """L5."""
    app = _app(_runner())
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _config(pilot, app)
        assert "openrouter" in _mine(screen)
        assert "openrouter" not in _addable(screen)


async def test_control_add_models_on_a_local_server_offers_that_server() -> None:
    """L6."""
    app = _app(_servers())
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _config(pilot, app)
        await _open_mine(pilot, screen)
        screen.query_one("#d-add", Button).press()
        await _settle(pilot)
        assert screen.query_one("#url", Input).value == _ONE
