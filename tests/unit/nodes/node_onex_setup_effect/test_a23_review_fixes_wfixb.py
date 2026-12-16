# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 review fixes (pull request 7450), worker wfixb.

Failure modes:
  T2-F1  Space on the Models link flips delegation.
  T1-1   Test on a busy Providers tab says Testing and runs nothing.
  T1-3   Save on a loading or changed Add models page says nothing.
  T3-F4  Up and Down do not scroll an open task in /resume.
  T1-2   A good action whose re-read fails shows the generic warning only.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _app,
    _changes,
    _enter,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


def _switches(backend: Backend) -> list[tuple[str, ...]]:
    return [
        c
        for c in backend.calls
        if c[:1] == ("delegation",) and c[1:2] in (("on",), ("off",))
    ]


async def test_space_on_models_link_does_not_flip_delegation() -> None:
    """T2-F1: Space with the Models link focused leaves delegation as it is."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        link = the_app.screen.query_one("#deleg-models")
        link.focus()
        await settle(pilot)
        assert the_app.screen.focused is link
        before = len(backend.calls)
        await pilot.press("space")
        await settle(pilot, 12)
        assert [
            c
            for c in backend.calls[before:]
            if c[:1] == ("delegation",) and len(c) > 1 and c[1] in ("on", "off")
        ] == []


def _note_text(the_app, selector: str = "#note") -> str:
    return " ".join(text_in(the_app, the_app.screen.query_one(selector)).split())


async def test_testing_note_is_not_written_while_the_tab_is_busy() -> None:
    """T1-1: Test while another action runs says still working, not Testing."""
    backend = Backend()
    the_app = app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        screen = the_app.screen
        table = screen.query_one("#providers")
        table.focus()
        await settle(pilot)
        assert screen.current(), "a provider of yours is under the cursor"
        screen._busy = True
        before = len(backend.calls)
        screen.action_test()
        await settle(pilot, 12)
        shown = _note_text(the_app)
        assert "testing" not in shown.lower(), shown
        assert " ".join(tui_design().words["still_working"].split()) in shown, shown
        assert backend.calls[before:] == []


async def test_save_says_why_when_the_list_is_not_ready_or_changed() -> None:
    """T1-3: ctrl+s with a tick but no ready list says why and saves nothing."""
    made, backend = _app()
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "anthropic")
        screen = made.screen
        screen.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter")
        await _wait_for_models(pilot)
        screen = made.screen
        rows = screen.query_one("#mt-rows")
        rows.move_cursor(row=rows.get_row_index("anthropic\t" + _FIRST))
        await pilot.press("space")
        words = tui_design().words
        for accepted, listed, key in (
            (False, screen._listed, "add_save_wait"),
            (True, None, "add_save_changed"),
        ):
            screen._accepted = accepted
            screen._listed = listed
            screen._note("")
            await settle(pilot)
            await pilot.press("ctrl+s")
            await settle(pilot, 12)
            shown = " ".join(str(screen.query_one("#note").render()).split())
            assert " ".join(words[key].split()) in shown, (key, shown)
        assert _changes(backend) == []


def _past_task(answer: str) -> PastTask:
    return PastTask(
        at=datetime(2026, 12, 4, 9, 0, tzinfo=UTC),
        prompt="explain a regex",
        answer=answer,
        model="Qwen3.8-27B",
        ok=True,
        saved_usd=None,
    )


async def test_arrows_scroll_an_open_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """T3-F4: Down scrolls the open task's card, not the hidden list."""
    long_answer = "\n\n".join(f"line {n} of the answer" for n in range(120))
    monkeypatch.setattr(cli_tui, "read_history", lambda: (_past_task(long_answer),))
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        await pilot.press("enter")
        await settle(pilot, 12)
        card = the_app.screen.query_one("#resume-card")
        assert card.display
        assert card.max_scroll_y > 0
        await pilot.press("down", "down", "down")
        await settle(pilot, 12)
        assert card.scroll_y > 0, card.scroll_y


async def test_a_good_action_whose_reread_fails_still_shows_its_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1-2: the outcome shows first; the failed read-again is worded as such."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        screen = the_app.screen

        async def reread() -> None:
            raise RuntimeError("the read failed")

        monkeypatch.setattr(the_app, "load_selection", reread)

        async def action(_app):
            return "Ready: the model answered."

        screen._run(action)
        await settle(pilot, 20)
        shown = _note_text(the_app)
        words = tui_design().words
        assert "Ready: the model answered." in shown, shown
        assert " ".join(words["problem_refresh"].split()) in shown, shown
        assert " ".join(words["problem_config"].split()) not in shown, shown
