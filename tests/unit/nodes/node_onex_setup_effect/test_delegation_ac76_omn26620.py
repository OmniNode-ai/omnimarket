# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator asked to show which model is tried first (OMN-26620 AC76).

Failure modes:
  D1  Claude Code names a stale pick or gives no way to reach Models.
  D2  after a switch the restart note pushes the links off an 80x24 window.
  D3  a note longer than the window is cut, and no key brings its end into view.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from textual.widgets import Static

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    GEMINI,
    app,
    command,
    model_entry,
    offline,
    panels,
    screen_text,
    selection,
    settle,
    start,
    text_in,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_guard_omn26620 import (
    _Store,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]
SIZES = [(120, 34), (80, 24)]


@pytest.mark.parametrize("size", SIZES)
async def test_delegation_names_first_model(size: tuple[int, int]) -> None:
    """D1. The router can skip a model that is still the saved pick."""
    shown = usage().model_copy(update={"order": (GEMINI,)})
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        panel = text_in(the_app, panels(the_app)["Claude Code"])
        assert "Tasks try gemini-3-flash first." in panel, panel
        assert "Models ▸" in panel
        none_ready = selection().model_copy(
            update={"entries": (model_entry(GEMINI, status="failed"),)}
        )
        the_app.screen.selection_read(none_ready)
        await settle(pilot)
        # AC86 uses one warning for both a failed selection and an empty setup.
        warning = text_in(the_app, the_app.screen.query_one("#dnote"))
        assert (
            " ".join(warning.split())
            # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
            == "No model can run tasks yet. Add a provider on Providers (/config)."
        )
        await pilot.click("#deleg-models")
        await settle(pilot)
        assert the_app.screen.TAB == "model"


async def _scrolled_within(
    the_app, pilot, selector: str, seconds: float = 10.0
) -> float:
    """The widget's scroll offset once it moves, however loaded the runner is (a
    one-shot read after a fixed settle saw 0.0 on a starved runner)."""
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        offset = the_app.screen.query_one(selector).scroll_y
        if offset > 0 or asyncio.get_running_loop().time() >= deadline:
            return offset
        await pilot.pause(0.1)


async def test_the_links_stay_in_view_after_switching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D2."""
    restart = "Restart Claude Code, or run /reload-plugins, to apply this."
    store = _Store(selection().entries, enabled=True)
    for state, skill in (("on", "enabled"), ("off", "disabled")):
        store._by_command[("delegation", state)] = json.dumps(
            {"status": state, "skill": skill, "restart_note": restart}
        )
    the_app = store.make_app()
    load_status = the_app._load_status

    async def current_status():
        status = await load_status()
        return status.model_copy(
            update={
                "hooks": {
                    **status.hooks,
                    "skill": "enabled" if store.enabled else "disabled",
                    "automatic_hook": "on" if store.enabled else "off",
                    # As the real status reads: the panel's plugin line.
                    "plugin": "on" if store.enabled else "off",
                }
            }
        )

    the_app._load_status = current_status
    # Keep transient toasts out of the compositor sample.
    monkeypatch.setattr(the_app, "notify", lambda *_a, **_kw: None)
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        for state in ("open", "off", "on"):
            if state != "open":
                await pilot.press("space")
                await settle(pilot, 18)
                assert store.enabled is (state == "on")
                assert restart == " ".join(
                    text_in(the_app, the_app.screen.query_one("#dnote")).split()
                )
            frame = screen_text(the_app)
            assert "Models ▸" in frame, frame
            assert "Dashboard ▸" in frame, frame


async def test_a_note_longer_than_the_window_is_read_with_pgdn() -> None:
    """D3: and the switch and both links keep their place."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        note = the_app.screen.query_one("#dnote", Static)
        the_app.screen._put_note(note, "\n".join(f"line {n}." for n in range(30)))
        await settle(pilot)
        frame = screen_text(the_app)
        assert "line 0." in frame, frame
        assert "line 29." not in frame, frame
        await pilot.press("pagedown", "pagedown", "pagedown")
        assert await _scrolled_within(the_app, pilot, "#dnote-box") > 0
        await pilot.press(*["pagedown"] * 4)
        await settle(pilot)
        frame = screen_text(the_app)
        for words in ("Delegation is on", "line 29.", "Models ▸", "Dashboard ▸"):
            assert words in frame, frame
