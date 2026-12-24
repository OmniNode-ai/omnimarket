# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Adding a provider stays in the app, and nothing is saved when its check fails
(OMN-26620 AC61, AC52).

The operator 2026-12-04, on the text wizard over the app: adding a provider must
stay in the app.

Failure modes:
  G1  a key on Config suspends the app to run `onex setup` (the text wizard).
  G2  Ctrl+G, or any binding, still reaches the wizard.
  G3  the key window passes on a key whose check failed or never ran.
  G4  a key that passes is not passed on, so a good key cannot be added.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tui_parts
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    settle,
    start,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


class _Listing:
    def __init__(self, outcome: str) -> None:
        self.outcome = outcome
        self.models = ("m1", "m2") if outcome == "listed" else ()
        self.message = (
            "The provider rejected this key." if outcome == "rejected" else None
        )


def _lister(outcome: str):
    def listing(provider: str, key: str) -> Any:
        del provider, key
        return _Listing(outcome)

    return listing


async def _open_key_window(pilot, the_app, *, open_page: bool = True) -> None:
    """Enter on the first provider under Available to add."""
    if open_page:
        await command(pilot, "config")
    table = the_app.screen.query_one("#providers")
    yours = the_app.screen._set_up()
    row = next(
        i
        for i, key in enumerate(table.rows)
        if not str(key.value).startswith("_")
        and str(key.value) not in yours
        and cli_tui._hosted(str(key.value))
    )
    table.move_cursor(row=row)
    table.focus()
    await settle(pilot)
    await pilot.press("enter")
    await settle(pilot, 12)
    assert type(the_app.screen).__name__ == "KeyScreen", the_app.screen


def test_no_guided_setup_binding() -> None:
    """G2: no screen binds Ctrl+G or `a`, and the app has no wizard to run."""
    for name, screen in [
        one for part in tui_parts.modules() for one in vars(part).items()
    ]:
        if isinstance(screen, type) and hasattr(screen, "BINDINGS"):
            for binding in getattr(screen, "BINDINGS", ()):
                keys = getattr(binding, "key", "")
                action = getattr(binding, "action", "")
                assert "ctrl+g" not in keys.split(","), (name, keys)
                assert "guided_setup" not in action, (name, action)
    assert not hasattr(cli_tui.OnexTui, "guided_setup")
    config_keys = {
        key
        for binding in cli_tui.ProvidersScreen.BINDINGS
        for key in getattr(binding, "key", "").split(",")
    }
    assert "a" not in config_keys, config_keys


async def test_add_provider_stays_in_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """G1: Enter on a provider not added opens the key window; Ctrl+G does
    nothing; the terminal runner is never called."""
    calls: list[tuple[str, ...]] = []
    the_app = app()
    monkeypatch.setattr(
        the_app._runner,
        "in_terminal",
        lambda argv: calls.append(argv) or 0,
        raising=False,
    )
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await pilot.press("ctrl+g")
        await settle(pilot, 12)
        assert type(the_app.screen).__name__ == "ProvidersScreen", the_app.screen
        await _open_key_window(pilot, the_app, open_page=False)
    assert calls == [], calls


@pytest.mark.parametrize("outcome", ["rejected", "error"])
async def test_add_window_checks_before_saving(
    outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G3: a key that fails its check, or whose check cannot run, is not passed
    on: the window stays open and nothing is saved."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await _open_key_window(pilot, the_app)
        window = the_app.screen
        if outcome == "error":

            def broken(provider: str, key: str) -> Any:
                raise OSError("no network")

            window._list_models = broken
        else:
            window._list_models = _lister(outcome)
        kept: list[object] = []
        monkeypatch.setattr(window, "dismiss", lambda value=None: kept.append(value))
        window.query_one("#ks-field").value = "sk-test-" + "x" * 40
        await pilot.press("enter")
        await settle(pilot, 20)
        assert kept == [], kept


async def test_a_key_that_passes_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """G4: Enter before the check ends checks it, then passes the key on."""
    the_app = app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await _open_key_window(pilot, the_app)
        window = the_app.screen
        window._list_models = _lister("listed")
        kept: list[object] = []
        monkeypatch.setattr(window, "dismiss", lambda value=None: kept.append(value))
        key = "sk-test-" + "y" * 40
        window.query_one("#ks-field").value = key
        await pilot.press("enter")
        await settle(pilot, 20)
        assert kept == [key], kept
