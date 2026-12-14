# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dashboard tab, mockup page 7 (OMN-26620 AC12).

Failure modes this suite is written against (enumerated before the code):
  E1  the Local panel does not say its state. (Page 05 of D+ replaced the
      "Local dashboard" title row and its process id.)
  E2  the address is missing from the running status, or shows while stopped.
  E3  the buttons are not the mockup's: Open in browser and Stop while
      running, Start while stopped; a Cancel button or both sets at once.
  E4  a stopped dashboard still prints the CLI's fix (a command with flags).
  E5  more than one instruction line: a second sentence beside the footer.
  E6  s does not switch (start when stopped, stop when running).
  E7  a failure shows the CLI's text instead of "Could not start the
      dashboard. Run /doctor.", or its raw cause.
  E8  a status read that raises ends the TUI or shows the raw cause.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import text_in
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_dashboard import (
    _FIX,
    _URL,
    _Dashboard,
)

pytestmark = pytest.mark.unit


def _line(text: str, needle: str) -> str:
    for line in text.splitlines():
        if needle in line:
            return line
    raise AssertionError(f"no line holds {needle!r}:\n{text}")


async def _text(size: tuple[int, int], running: bool, **kwargs: object) -> str:
    app = sup.app(_Dashboard(running=running, **kwargs))
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "dashboard")
        return sup.screen_text(app)


@pytest.mark.parametrize("size", sup.SIZES)
async def test_the_local_panel_says_its_state(size: tuple[int, int]) -> None:
    """E1."""
    # AC77 capitalizes the state and puts the address on its line.
    for running, said in ((True, "● Running"), (False, "○ Stopped")):
        text = await _text(size, running)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 37): below 30 rows
        # the local dashboard is one line, "Local dashboard  <state>".
        local = "─ Local" if size[1] >= 30 else "Local dashboard  "
        assert text.index(local) < text.index(said), text


@pytest.mark.parametrize("size", sup.SIZES)
async def test_address_shows_only_while_running(size: tuple[int, int]) -> None:
    """E2."""
    running = await _text(size, True)
    assert _URL in running
    assert _URL in _line(running, "● Running"), running
    assert _URL not in await _text(size, False)


@pytest.mark.parametrize("size", sup.SIZES)
async def test_buttons_follow_the_state(size: tuple[int, int]) -> None:
    """E3."""
    # Review R9: the hint line's keys follow the state in place of buttons.
    running = await _text(size, True)
    assert "s stop" in _line(running, "enter open in browser")
    assert "s start" not in running
    stopped = await _text(size, False)
    assert "s start" in stopped
    assert "open in browser" not in stopped
    for text in (running, stopped):
        assert "Cancel" not in text, text


@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_stopped_dashboard_does_not_print_the_clis_fix(
    size: tuple[int, int],
) -> None:
    """E4."""
    text = await _text(size, False)
    assert "onex setup" not in text
    assert _FIX[:20] not in text
    assert "Not running" not in text


@pytest.mark.parametrize("size", sup.SIZES)
async def test_the_only_instruction_is_the_footer_line(size: tuple[int, int]) -> None:
    """E5."""
    running = await _text(size, True)
    assert "enter open in browser · s stop · r refresh · esc back · ? keys" in running
    assert "Press Enter" not in running
    assert "onex dashboard open" not in running
    stopped = await _text(size, False)
    assert "s start · r refresh · esc back · ? keys" in stopped


async def test_s_switches_and_x_does_nothing() -> None:
    """E6."""
    run = _Dashboard(running=False)
    app = sup.app(run)
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.open_tab(pilot, app, "dashboard")
        await pilot.press("s")
        await sup.settle(pilot, 16)
        assert ("dashboard", "start", "--json") in run.calls
        assert "● Running" in sup.screen_text(app)
        await pilot.press("s")
        await sup.settle(pilot, 16)
        assert run.calls.count(("dashboard", "stop", "--json")) == 1
        assert "○ Stopped" in sup.screen_text(app)
        await pilot.press("s")
        await sup.settle(pilot, 16)
        await pilot.press("x")  # amendment 16 AC63: x no longer stops
        await sup.settle(pilot, 16)
        assert (
            run.calls.count(("dashboard", "stop", "--json")) == 1
        )  # AC77 reserves x for removal.


@pytest.mark.parametrize("size", sup.SIZES)
async def test_a_failed_start_says_it_in_plain_words(size: tuple[int, int]) -> None:
    """E7."""
    app = sup.app(_Dashboard(running=False, start_fails=True))
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "dashboard")
        await pilot.press("s")
        await sup.settle(pilot, 20)
        text = sup.screen_text(app)
    assert "Could not start the dashboard. Press r to refresh." in text, text
    assert "onex setup" not in text
    assert "did not work" not in text


class _Raising(_Runner):
    def __init__(self, error: str) -> None:
        super().__init__([])
        self._error = error

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:1] == ("dashboard",):
            raise OSError(13, "Permission denied", self._error)
        return await super().capture(argv, stdin)


@pytest.mark.parametrize("size", sup.SIZES)
async def test_no_raw_error_on_screen_when_the_state_cannot_be_read(
    size: tuple[int, int], tmp_path: Path
) -> None:
    """AC9, E8."""
    app = sup.app(_Raising(str(sup.planted_path(tmp_path))))
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "dashboard")
        await sup.settle(pilot, 15)
        text = sup.screen_text(app)
        # AC64 puts the reason in the status and leaves one action in the note.
        state = " ".join(text_in(app, app.screen.query_one("#bstate")).split())
        note = " ".join(text_in(app, app.screen.query_one("#bnote")).split())
    sup.assert_no_raw(text, tmp_path)
    assert "Not working: dashboard status unavailable" in state
    assert note == "Press r to refresh."


# C1 the cloud dashboard is not named as coming soon; C2 its address or a way to
# open it is still there; C3 a key or a click still opens it; C4 a small screen
# cuts something off; C5 the local dashboard changes (the tests above and below)
@pytest.mark.parametrize("size", [*sup.SIZES, (80, 24)])
@pytest.mark.parametrize("running", [True, False])
async def test_the_cloud_dashboard_is_coming_soon(
    size: tuple[int, int], running: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1, C2, C4. Even for a signed-in person whose environment has an address."""
    from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in

    monkeypatch.setattr(
        sign_in,
        "signed_in_dashboard",
        lambda: ("https://cloud.test", "https://cloud.test/auth/login"),
    )
    app = sup.app(_Dashboard(running=running))
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "dashboard")
        text = sup.screen_text(app)
        assert "cloud.test" not in text
        assert "Open cloud" not in text
        assert "open cloud" not in text
        assert "? keys" in text
        if size[1] < 30:
            # Amended 2026-12-06 (OMN-26620 Amendment 23, item 37): below 30
            # rows Local and Cloud share one line, Cloud at its right.
            assert text.index("Local dashboard") < text.index("Cloud: coming soon"), (
                text
            )
            return
        assert text.index("─ Local") < text.index("─ Cloud")
        assert "○ Coming soon" in text
        soon = app.screen.query_one("#csoon").region
        assert soon.height == 1
        assert soon.bottom <= app.screen.query_one("#hint").region.y


@pytest.mark.parametrize("running", [True, False])
async def test_nothing_opens_the_cloud_dashboard(running: bool) -> None:
    """C3."""
    run = _Dashboard(running=running)
    app = sup.app(run)
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.open_tab(pilot, app, "dashboard")
        await pilot.press("c")
        for place in ("#cloud-panel", "#csoon"):
            await pilot.click(place)
        await sup.settle(pilot, 16)
        assert [c for c in run.calls if c[:2] == ("dashboard", "open")] == []
        assert not app.screen.query("#copen")


async def test_the_local_one_opens_the_local_command() -> None:
    """C3."""
    run = _Dashboard(running=True)
    app = sup.app(run)
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.open_tab(pilot, app, "dashboard")
        await pilot.press("enter")
        await sup.settle(pilot, 16)
        opened = [c for c in run.calls if c[:2] == ("dashboard", "open")]
        assert opened == [("dashboard", "open", "--local", "--json")]
