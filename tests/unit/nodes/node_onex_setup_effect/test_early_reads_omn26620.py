# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A data read that lands before a tab is built (OMN-26620).

Tabs switched quickly are handed reads while their widgets are still being
mounted. A tab is held half built here, at each of its containers in turn.

Failure modes this suite is written against (enumerated before the code):
  R1  the read raises, which closes the app (NoMatches('#deleg-first')).
  R2  the read is dropped, so the built tab does not show it.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from textual.screen import Screen
from textual.widget import Widget

from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import usage

pytestmark = [pytest.mark.unit, pytest.mark.timeout(240)]

_TABS = (
    "config",
    "model",
    "delegation",
    "dashboard",
    "docker",
    "metering",
    "themes",
    "resume",
)
#: Every tab at the smallest window, where a resize does the most; Delegation,
#: where the crash was seen, at a wide one too.
_CASES = [(tab, (80, 24)) for tab in _TABS] + [("delegation", (120, 36))]


def _deliver(screen: Any) -> None:
    """Every read the app hands an open tab, as it hands it."""
    screen.selection_read(sup.selection())
    for read in ("usage_read", "restyle"):
        if hasattr(screen, read):
            getattr(screen, read)()
    if hasattr(screen, "show_state"):
        screen.show_state("hook", {"prompt_hook": "installed"})
    screen.refresh_selection()
    screen.on_resize()


async def _wait(times: int = 30) -> None:
    for _ in range(times):
        await asyncio.sleep(0.01)


async def _held_at(
    monkeypatch: pytest.MonkeyPatch, tab: str, stop: int, size: tuple[int, int]
) -> tuple[bool, str]:
    """Open ``tab``, hold its ``stop``-th container before its children mount,
    deliver the reads, then let it finish. (whether it was held, the screen)."""
    original = Widget.mount_composed_widgets
    reached, release = asyncio.Event(), asyncio.Event()
    screen: Screen[object] | None = None
    seen = 0

    async def mount(self: Widget, widgets: list[Widget]) -> None:
        nonlocal seen
        ours = screen is not None and (self is screen or screen in self.ancestors)
        if ours and widgets and not release.is_set():
            at, seen = seen, seen + 1
            if at == stop:
                reached.set()
                await release.wait()
        await original(self, widgets)

    async def load_usage() -> Any:
        return usage(task_title="Summarise the release notes")

    monkeypatch.setattr(Widget, "mount_composed_widgets", mount)
    made = sup.app(load_usage=load_usage)

    async def load_selection() -> Any:
        return sup.selection()

    made.load_selection = load_selection
    async with made.run_test(size=size) as pilot:
        await sup.settle(pilot, 4)
        made.usage = await load_usage()
        screen = made._build_tab(tab, sup.selection())
        screen.reading = True
        pushed = made.push_screen(screen)
        for _ in range(100):
            if reached.is_set() or screen.is_mounted:
                break
            await asyncio.sleep(0.01)
        held = reached.is_set()
        if held:
            try:
                _deliver(screen)
                await _wait()
            finally:
                release.set()
        await pushed
        await sup.settle(pilot)
        if not held:  # the control: the same reads on the built tab
            _deliver(screen)
        await _wait()
        await sup.settle(pilot)
        assert made.screen is screen
        assert not screen.reading, "the first read was dropped"
        return held, sup.screen_text(made)


@pytest.mark.parametrize(("tab", "size"), _CASES)
async def test_a_read_before_the_tab_is_built_is_shown_once_it_is(
    monkeypatch: pytest.MonkeyPatch, tab: str, size: tuple[int, int]
) -> None:
    """R1, R2: held at every container, the tab ends as it does when the same
    reads reach it built."""
    held, built = await _held_at(monkeypatch, tab, -1, size)
    assert not held
    problems: list[str] = []
    for stop in range(60):
        try:
            held, text = await _held_at(monkeypatch, tab, stop, size)
        except Exception as error:
            problems.append(f"held at container {stop}: {error!r}"[:200])
            continue
        if not held:
            break
        if text != built:
            problems.append(f"held at container {stop}: the screen differs")
    assert not problems, "\n".join(problems)
