# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/feedback opens a new issue on GitHub, and onex sends nothing (OMN-26620 AC226).

Failure modes, listed before the code:

E1  no page opens, or one on which no issue can be written
E2  the version or the system is missing or wrong, so nobody can tell what was used
E3  a task, an answer, a path, a model, a server, an account or a key stands in the address
E4  onex sends something itself, or takes /feedback for a task
E5  where no browser opens, the person is left without the address
E6  the prompt is stuck until the browser has opened
"""

from __future__ import annotations

import platform
import socket
import sys
import threading
from importlib.metadata import PackageNotFoundError, metadata
from importlib.metadata import version as metadata_version
from urllib.parse import parse_qsl, urlsplit

import pytest

from omnimarket.nodes.node_onex_setup_effect import tui_base
from omnimarket.nodes.node_onex_setup_effect.handlers import system_programs
from omnimarket.nodes.node_onex_setup_effect.handlers.system_programs import (
    system_name,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    offline,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_conversation_omn26620_a30 import (
    _answered,
    _app,
    _ask,
    _Models,
    models,
)
from tests.unit.nodes.node_onex_setup_effect.test_open_cloud_dashboard_omn26620_a32 import (
    _Browser,
    browser,
)

pytestmark = pytest.mark.unit

__all__ = ["browser", "models", "offline", "pytestmark"]

ISSUE = "https://github.com/OmniNode-ai/omnimarket/issues/new"
PRIVATE = "Explain the salary list of quokkaberry"


@pytest.fixture(autouse=True, params=["0.0.9", ""], ids=["installed", "from source"])
def version(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """The onex that a customer installed, or one that runs from its source."""
    found = metadata_version

    def told(package: str) -> str:
        if package != "omninode-onex":
            return found(package)
        if not request.param:
            raise PackageNotFoundError(package)
        return str(request.param)

    monkeypatch.setattr(tui_base.importlib.metadata, "version", told)
    return request.param or "?"


def _used(version: str) -> str:
    """What the report says about the program, in a window of 100x30."""
    return f"onex {version} · {system_name()} · window 100x30"


async def test_ac226_the_page_holds_the_version_the_system_and_no_more(
    browser: _Browser, models: _Models, version: str
) -> None:
    """E1, E2, E3, E4."""
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await _answered(pilot, models, PRIVATE)
        await _ask(pilot, "/feedback", lambda: bool(browser.asked))
        said = "GitHub gets these two and your window's size"
        assert await until(
            pilot, lambda: said in " ".join(screen_text(the_app).split())
        ), screen_text(the_app)
    (address,) = browser.asked
    page = urlsplit(address)
    assert f"{page.scheme}://{page.netloc}{page.path}" == ISSUE
    assert dict(parse_qsl(page.query, strict_parsing=True)) == {
        "title": "onex: ",
        "body": f"**What happened, or what would you like?**\n\n\n\n{_used(version)}\n",
    }
    assert [task for _, task, _ in models.sent] == [PRIVATE]


async def test_ac226_onex_itself_connects_to_nobody(
    browser: _Browser, models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E4: the browser is a stand-in, so any connection would be onex's own."""
    reached: list[object] = []

    def reach(*to: object) -> None:
        reached.append(to[-1])

    the_app = _app(models)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        with monkeypatch.context() as patch:
            for name in ("connect", "connect_ex", "sendto"):
                patch.setattr(socket.socket, name, reach)
            patch.setattr(socket, "getaddrinfo", reach)
            await _ask(pilot, "/feedback", lambda: bool(browser.asked))
            await settle(pilot, 20)
            assert reached == []
            with socket.socket() as own:  # the positive control
                own.connect(("192.0.2.1", 9))
            assert reached == [("192.0.2.1", 9)]


async def test_ac226_without_a_browser_the_words_say_where_to_write(
    browser: _Browser, models: _Models, version: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E5."""
    monkeypatch.setattr(system_programs, "open_page", lambda _: False)
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        said = (
            f"No browser could be opened here. Write to us at {ISSUE} and add this: "
            f"{_used(version)}"
        )
        await _ask(
            pilot, "/feedback", lambda: said in " ".join(screen_text(the_app).split())
        )
    assert not browser.asked


async def test_ac226_a_slow_browser_does_not_hold_the_prompt_up(
    browser: _Browser, models: _Models, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E6."""
    asked, opened = threading.Event(), threading.Event()

    def slow(_: str) -> bool:
        asked.set()
        return opened.wait(30)

    monkeypatch.setattr(system_programs, "open_page", slow)
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30)) as pilot:
        try:
            await settle(pilot, 6)
            await _ask(pilot, "/feedback", asked.is_set)
            await pilot.press(*"hello")
            assert the_app.query_one("#prompt").value == "hello"
            assert not opened.is_set()
        finally:
            opened.set()


@pytest.mark.parametrize("opens", [True, False])
async def test_ac226_a_browser_that_answers_after_onex_closed_changes_nothing(
    browser: _Browser, models: _Models, monkeypatch: pytest.MonkeyPatch, opens: bool
) -> None:
    """The screens are gone by then: there is nowhere to write."""
    asked: list[str] = []

    def late(address: str) -> bool:
        asked.append(address)
        return opens

    monkeypatch.setattr(system_programs, "open_page", late)
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
    await the_app._open_feedback()
    assert len(asked) == 1


async def test_ac226_the_menu_lists_it(browser: _Browser, models: _Models) -> None:
    """E1."""
    the_app = _app(models)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await settle(pilot, 6)
        await pilot.press(*"/feed")
        assert await until(
            pilot, lambda: "report a problem or an idea" in screen_text(the_app)
        )
        await pilot.press("enter")
        assert await until(pilot, lambda: bool(browser.asked))


@pytest.mark.parametrize(
    ("system", "known", "name"),
    [
        ("darwin", {"mac_ver": ("26.6", ("", "", ""), "arm64")}, "macOS 26.6"),
        (
            "linux",
            {"freedesktop_os_release": {"PRETTY_NAME": "Ubuntu 24.04.3 LTS"}},
            "Ubuntu 24.04.3 LTS",
        ),
        ("linux", {"freedesktop_os_release": OSError()}, "Linux"),
        ("win32", {"system": "Windows", "release": "11"}, "Windows 11"),
    ],
)
def test_ac226_the_system_is_named_as_its_maker_does(
    monkeypatch: pytest.MonkeyPatch, system: str, known: dict[str, object], name: str
) -> None:
    """E2, E3: the kernel's own name can hold the name of a person or a company."""

    def says(value: object) -> object:
        def read() -> object:
            if isinstance(value, Exception):
                raise value
            return value

        return read

    monkeypatch.setattr(sys, "platform", system)
    for part, value in known.items():
        monkeypatch.setattr(platform, part, says(value))
    monkeypatch.setattr(platform, "version", lambda: "#1 built-by-quokkaberry")
    assert system_name() == name


def test_ac226_the_issue_is_written_where_onex_comes_from() -> None:
    """E1."""
    links = metadata("omnimarket").get_all("Project-URL") or []
    homes = {link.partition(", ")[2] for link in links}
    assert ISSUE.removesuffix("/issues/new") in homes, homes
