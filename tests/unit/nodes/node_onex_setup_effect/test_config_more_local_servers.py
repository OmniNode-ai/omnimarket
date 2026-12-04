# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/config adds any number of local model servers, not only the first.

Failure modes:
  L1  with one local server set up, Local Model is no longer offered again, so a second
      server cannot be added, or its row says it is not added.
  L2  picking it there offers the first server's address, or opens the first
      server's models, so the second address is never asked for.
  L3  the second address is not what the models are read from.
  L4  Test or Remove on the add row acts on the server already set up.
  L5  a hosted provider with a key comes back as one to add (control).
  L6  Enter on your own server's row no longer opens it (control).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from textual.widgets import Input

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeyScreen,
    OnexTui,
    ProvidersScreen,
    SetupScreen,
)
from tests.unit.nodes.node_onex_setup_effect.test_config_providers_table import (
    _cells,
    _config,
    _make,
    _rows,
    _runner,
    _settle,
    _table,
    _wait,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _status,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

_ONE = "http://one.test:8000"
_TWO = "http://two.test:8000"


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


def _app() -> tuple[OnexTui, _Runner]:
    runner = _Runner(
        [],
        by_command={
            ("models", "list"): _stored_one(),
            ("models", "connections"): json.dumps(
                {"status": "ready", "connections": []}
            ),
            ("models", "discover"): json.dumps({"models": ["model-two"]}),
        },
    )
    app = OnexTui(
        root=_root, runner=runner, load_status=_status, read_server=lambda *_a: {}
    )
    return app, runner


async def _available(pilot: Any, app: OnexTui) -> ProvidersScreen:
    screen = await _config(pilot, app)
    for _ in range(200):
        if "local" in _rows(screen) and "add:local" in _rows(screen):
            break
        await pilot.pause(0.05)
    assert "local" in _rows(screen)
    _table(screen).focus()
    await _settle(pilot, 3)
    return screen


async def _on(pilot: Any, app: OnexTui, row: str) -> ProvidersScreen:
    screen = await _available(pilot, app)
    table = _table(screen)
    table.move_cursor(row=table.get_row_index(row))
    await _settle(pilot)
    return screen


async def _on_local(pilot: Any, app: OnexTui) -> ProvidersScreen:
    """The row that adds another local server."""
    return await _on(pilot, app, "add:local")


async def test_local_model_stays_available_and_says_another_can_be_added() -> None:
    """L1."""
    app, _ = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _available(pilot, app)
        assert "add another server" in _cells(screen, "add:local")[1]
        assert "not added" in _cells(screen, "anthropic")[1]
        assert "not tested" in _cells(screen, "local")[1]


async def test_a_second_server_is_asked_for_and_read_at_its_own_address() -> None:
    """L2 and L3."""
    app, runner = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        # AC71 puts another server at the end of the existing provider's model window.
        await _on(pilot, app, "local")
        await pilot.press("enter")
        await _wait(pilot)
        rows = app.screen.query_one("#mt-rows")
        assert list(rows.rows)[-1].value == "another-server"
        rows.move_cursor(row=rows.row_count - 1)
        rows.focus()
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, KeyScreen)
        field = app.screen.query_one("#ks-field", Input)
        assert field.value == ""
        field.value = _TWO
        await _wait(pilot)
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        await _wait(pilot)
        assert app.screen.query_one("#url", Input).value == _TWO
        read = {
            c[c.index("--url") + 1]
            for c in runner.calls
            if c[:2] == ("models", "discover")
        }
        assert read == {_ONE, _TWO}


async def test_test_and_remove_do_nothing_on_the_add_row() -> None:
    """L4."""
    app, runner = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _on_local(pilot, app)
        before = list(runner.calls)
        for key in ("x", "t"):
            await pilot.press(key)
            await _settle(pilot)
            assert app.screen is screen
        assert runner.calls == before


async def test_control_a_hosted_provider_set_up_is_still_not_offered_again() -> None:
    """L5."""
    app, _ = _make(_runner())
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await _config(pilot, app)
        assert "openrouter" in _rows(screen)
        assert "add:openrouter" not in _rows(screen)


async def test_control_your_own_server_still_opens_from_your_row() -> None:
    """L6."""
    app, _ = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        await _on(pilot, app, "local")
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, SetupScreen)
        assert app.screen.query_one("#url", Input).value == _ONE
