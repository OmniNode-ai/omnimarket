# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The key c on the Dashboard page opens the cloud dashboard (OMN-26620 AC213).

Its address was a link: whoever works with the keys alone had to type it into a browser.

Failure modes, listed before the code:

C1  the key does nothing, or opens the local dashboard
C2  it opens another address than the one that the page shows
C3  over ssh, without a screen or without a browser nothing happens and nothing is said
C4  what the browser prints lands in the middle of the TUI
C5  a browser that was not open yet, and stays open now, holds the page up
C6  no line of the page names the key, or that line gets longer than five keys (AC29)
"""

from __future__ import annotations

import stat
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.handlers.system_programs import open_page
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    offline,
    screen_text,
    settle,
    start,
    until,
)

pytestmark = pytest.mark.unit

__all__ = ["offline", "pytestmark"]


class _Browser:
    """This computer's program that opens a page; it notes what it was asked."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._asked = folder / "asked"

    def does(self, *lines: str) -> None:
        said = "\n".join(("#!/bin/sh", f'echo "$1" >> "{self._asked}"', *lines, ""))
        for name in ("open", "xdg-open"):  # on macOS and on Linux
            program = self._folder / name
            program.write_text(said, encoding="utf-8")
            program.chmod(program.stat().st_mode | stat.S_IXUSR)

    @property
    def asked(self) -> list[str]:
        return self._asked.read_text().split() if self._asked.exists() else []


@pytest.fixture
def browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Browser:
    folder = tmp_path / "programs"
    folder.mkdir()
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    monkeypatch.setenv("DISPLAY", ":7")
    for name in ("SSH_CONNECTION", "SSH_TTY"):
        monkeypatch.delenv(name, raising=False)
    made = _Browser(folder)
    made.does()
    return made


async def _press_c(pilot: Pilot[int]) -> None:
    await start(pilot)
    pilot.app.push_screen(await pilot.app.tab_screen("dashboard"))
    await settle(pilot, 10)
    await pilot.press("c")


@pytest.mark.parametrize("environment", ["dev", "staging", "prod"])
async def test_ac213_c_opens_the_address_that_the_page_shows(
    browser: _Browser, environment: str
) -> None:
    """C1, C2."""
    StoreSignInSession(onex_home=Path.home() / ".onex").choose_environment(environment)
    address = load_sign_in_environments()[1][environment].dashboard
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await _press_c(pilot)
        assert await until(pilot, lambda: bool(browser.asked))
        assert f"Open {urlparse(address).netloc}" in screen_text(the_app)
        assert await until(
            pilot, lambda: tui_design().dashboard.note_opened in screen_text(the_app)
        )
    assert browser.asked == [address]


@pytest.mark.parametrize(
    "why", ["over ssh", "without a screen", "it fails", "there is none"]
)
async def test_ac213_where_no_browser_opens_the_page_names_the_address(
    browser: _Browser, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """C3."""
    monkeypatch.setattr("sys.platform", "linux")
    if why == "over ssh":
        monkeypatch.setenv("SSH_CONNECTION", "192.0.2.1 5000 192.0.2.2 22")
    elif why == "without a screen":
        monkeypatch.delenv("DISPLAY")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    elif why == "it fails":
        browser.does("exit 3")
    else:
        monkeypatch.setenv("PATH", "")
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await _press_c(pilot)
        said = "No browser could be opened here. Open https://"
        assert await until(
            pilot, lambda: said in " ".join(screen_text(the_app).split())
        ), screen_text(the_app)
    assert bool(browser.asked) == (why == "it fails")


def test_ac213_a_browser_that_talks_and_stays_disturbs_nobody(
    browser: _Browser, capfd: pytest.CaptureFixture[str]
) -> None:
    """C4, C5."""
    browser.does('echo "Gtk-WARNING: no theme" >&2', "echo opening", "exec sleep 20")
    began = time.monotonic()
    assert open_page("https://example.com/")
    assert time.monotonic() - began < 10
    assert capfd.readouterr() == ("", "")


def test_ac213_the_page_names_the_key() -> None:
    """C6."""
    words = tui_design().words
    for state in ("running", "stopped", "unknown"):
        keys = words[f"hint_dashboard_{state}"].split(" · ")
        assert "c open cloud" in keys
        assert len(keys) <= 5, keys
