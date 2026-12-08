# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator wants "key → test → tick models" and "adding more models later".

Failure modes (OMN-26620 AC70-71):
* Moving from key to ticks loses the window, or writes before Save.
* A refused key exposes an upstream error or permits a write.
* Editing loses ticks, adds a stored model again, or skips testing new models.
* Removing the last ready model bypasses confirmation, or Keep it changes the setup.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _hosted_listing,
    _wait_for_models,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_FIRST = "qwen/qwen3.8-27b"
_NEW = "openrouter/free"


def _app(*, refused=False, last=False):
    entries = [model_entry(_FIRST)]
    if not last:
        entries.append(
            model_entry("local-model", provider="local", url="http://192.0.2.10")
        )
    backend = Backend()
    made = app(backend, chosen=lambda: ModelTuiSelection(entries=tuple(entries)))
    made._stored_key = lambda _: SecretStr("sk-or-v1-" + "x" * 20 + "da63")
    made._list_models, _ = _hosted_listing(
        outcome="rejected" if refused else "listed", message="private upstream error"
    )
    return made, backend


async def _enter(pilot, made, provider):
    await start(pilot)
    await command(pilot, "config")
    table = made.screen.query_one("#providers")
    table.move_cursor(
        row=next(i for i, k in enumerate(table.rows) if k.value == provider)
    )
    table.focus()
    await pilot.press("enter")
    await settle(pilot)


def _changes(backend):
    return [
        c
        for c in backend.calls
        if c[:2] in (("models", "add"), ("models", "remove"), ("models", "add-model"))
    ]


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_add_window_key_test_tick_save(size):
    made, backend = _app()
    async with made.run_test(size=size) as pilot:
        await _enter(pilot, made, "anthropic")
        assert "1 Key \u203a 2 Test \u203a 3 Models" in " ".join(
            screen_text(made).split()
        )
        made.screen.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter")
        await _wait_for_models(pilot)
        shown = " ".join(screen_text(made).split())
        assert "Add Anthropic" in shown
        assert "1 Key ✓ \u203a 2 Test ✓ \u203a 3 Models" in shown
        assert "esc back · ? keys" in shown
        # Amendment 17 orders available models by name. Select the intended model by id.
        rows = made.screen.query_one("#mt-rows")
        rows.move_cursor(row=rows.get_row_index("anthropic\t" + _FIRST))
        await pilot.press("space")
        assert _changes(backend) == []
        await pilot.press("ctrl+s")
        await settle(pilot, 15)
        assert _changes(backend) == [
            ("models", "add", "anthropic", "--model", _FIRST, "--json")
        ]


async def test_add_window_saves_nothing_on_fail():
    made, backend = _app(refused=True)
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "anthropic")
        window = made.screen
        window.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter", "ctrl+s")
        await settle(pilot)
        shown = screen_text(made)
        assert "Anthropic refused this key" in shown
        assert "Nothing was saved." in shown
        assert "private upstream error" not in shown
        assert made.screen is window
        await pilot.press("escape")
        assert not _changes(backend)


async def test_add_more_models_later():
    made, backend = _app()
    async with made.run_test(size=(80, 24)) as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        table = made.screen.query_one("#found")
        assert [e.model_id for e in table.ticked] == [_FIRST]
        assert "Key sk-or-v1-…da63" in screen_text(made)
        await pilot.press("space", "down", "space", "ctrl+s")
        await settle(pilot, 15)
        assert _changes(backend) == [
            ("models", "add-model", "openrouter", "--model", _NEW),
            ("models", "remove", "openrouter", "--model", _FIRST),
        ]
        # Model-specific tests now record the verified receipt for reopening.
        assert (
            "models",
            "test",
            "openrouter",
            "--model",
            _NEW,
            "--json",
        ) in backend.calls


async def test_untick_last_ready_asks():
    made, backend = _app(last=True)
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        await pilot.press("space", "ctrl+s")
        await settle(pilot)
        shown = screen_text(made)
        assert "Keep it" in shown
        assert "Remove anyway" in shown
        await pilot.press("enter")
        await settle(pilot)
        assert not _changes(backend)
        await pilot.press("ctrl+s")
        await settle(pilot)
        await pilot.click("#rm-yes")
        await settle(pilot, 15)
        assert len(_changes(backend)) == 1
        assert "--allow-last" in _changes(backend)[0]
