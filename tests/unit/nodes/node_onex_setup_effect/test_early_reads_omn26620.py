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
from collections.abc import Callable
from typing import Any

import pytest
from textual.screen import Screen
from textual.widget import Widget

from omnimarket.nodes.node_onex_setup_effect.cli_model_table import ModelTable
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ProviderModelsScreen
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline, usage
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST as _SAVED,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _app as _picker_app,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(240)]

_TABS = (
    "config",
    "model",
    "delegation",
    "dashboard",
    "docker",
    # AC48: /metering is no longer listed; it opens the Dashboard's Usage panel.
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


class _Hold:
    """Hold the ``stop``-th container of the screens ``ours`` names, before its
    children mount; -1 holds nothing."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        stop: int,
        ours: Callable[[object], bool],
    ) -> None:
        self.reached, self.release = asyncio.Event(), asyncio.Event()
        seen = 0
        original = Widget.mount_composed_widgets

        async def mount(widget: Widget, widgets: list[Widget]) -> None:
            nonlocal seen
            inside = any(ours(w) for w in (widget, *widget.ancestors))
            if inside and widgets and not self.release.is_set():
                at, seen = seen, seen + 1
                if at == stop:
                    self.reached.set()
                    await self.release.wait()
            await original(widget, widgets)

        monkeypatch.setattr(Widget, "mount_composed_widgets", mount)


async def _held_or_built(
    hold: _Hold, screen: Callable[[], Screen[object] | None]
) -> bool:
    """Wait until the container is held, or the screen is built without it.
    No pilot pause: it waits for the held screen's own messages."""
    for _ in range(10_000):
        found = screen()
        if hold.reached.is_set() or (found is not None and found.is_mounted):
            return hold.reached.is_set()
        await asyncio.sleep(0.001)
    raise AssertionError("the screen neither stopped at a container nor mounted")


async def _quiet(screen: Screen[object]) -> None:
    """Yield until the screen stops gaining widgets: everything outside the held
    container has mounted by then, so a read meets a part-built screen."""
    count, still = -1, 0
    while still < 20:
        await asyncio.sleep(0.001)
        now = len(list(screen.walk_children()))
        count, still = now, still + 1 if now == count else 0


async def _held_at(
    monkeypatch: pytest.MonkeyPatch, tab: str, stop: int, size: tuple[int, int]
) -> tuple[bool, str]:
    """Open ``tab``, hold its ``stop``-th container, deliver the reads, then let
    it finish. (whether it was held, the screen)."""
    screen: Screen[object] | None = None
    hold = _Hold(monkeypatch, stop, lambda w: w is screen)
    loaded = asyncio.Event()

    async def load_usage() -> Any:
        return usage(task_title="Summarise the release notes")

    made = sup.app(load_usage=load_usage)

    async def load_selection() -> Any:
        loaded.set()
        return sup.selection()

    made.load_selection = load_selection
    async with made.run_test(size=size) as pilot:
        await pilot.pause()
        made.usage = await load_usage()
        screen = made._build_tab(tab, sup.selection())
        screen.reading = True
        pushed = made.push_screen(screen)
        held = await _held_or_built(hold, lambda: screen)
        if held:
            try:
                await _quiet(screen)
                loaded.clear()
                _deliver(screen)
                await asyncio.wait_for(loaded.wait(), 10)
            finally:
                hold.release.set()
        await pushed
        await pilot.pause()
        if not held:  # the control: the same reads on the built tab
            loaded.clear()
            _deliver(screen)
            await asyncio.wait_for(loaded.wait(), 10)
        await pilot.pause()
        assert made.screen is screen
        assert not screen.reading, "the first read was dropped"
        return held, sup.screen_text(made)


async def _picker_held_at(
    monkeypatch: pytest.MonkeyPatch, stop: int
) -> tuple[bool, list[str], int]:
    """Open the provider's model picker before the setup is read, and let that
    read finish while the ``stop``-th container is held. (whether it was held,
    the ticked models, how often the first read was drawn)."""
    hold = _Hold(monkeypatch, stop, lambda w: isinstance(w, ProviderModelsScreen))
    drawn: list[object] = []
    show = ProviderModelsScreen._first_read_shown

    def spy(screen: ProviderModelsScreen) -> None:
        drawn.append(screen)
        show(screen)

    monkeypatch.setattr(ProviderModelsScreen, "_first_read_shown", spy)
    made, _ = _picker_app(last=True)
    loaded = asyncio.Event()
    read = made.load_selection

    async def load_selection() -> Any:
        selection = await read()
        loaded.set()
        return selection

    made.load_selection = load_selection
    async with made.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        made._selection = made._warming = None  # nothing read yet
        loaded.clear()
        opening = asyncio.create_task(made.open_add_models("openrouter"))

        def window() -> Screen[object] | None:
            found = made.screen
            return found if isinstance(found, ProviderModelsScreen) else None

        try:
            held = await _held_or_built(hold, window)
            await asyncio.wait_for(loaded.wait(), 10)
        finally:
            hold.release.set()
        await opening
        screen = made.screen
        assert isinstance(screen, ProviderModelsScreen)
        table = screen.query_one("#found", ModelTable)
        for _ in range(300):  # the listing ticks the saved model when it lands
            if table.ticked:
                break
            await pilot.pause(0.05)
        await pilot.pause()
        assert not screen.reading, "the first read was dropped"
        ticked = table.ticked
        return held, [entry.model_id for entry in ticked], len(drawn)


async def test_the_model_picker_window_applies_an_early_read_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R1, R2: the window ``open_add_models(provider=...)`` opens."""
    problems: list[str] = []
    stops = 0
    for stop in range(60):
        with monkeypatch.context() as patch:
            held, ticked, drawn = await _picker_held_at(patch, stop)
        if (ticked, drawn) != ([_SAVED], 1):
            problems.append(f"container {stop}: ticked {ticked}, drawn {drawn}")
        if not held:
            break
        stops += 1
    assert stops, "the window was never held"
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(("tab", "size"), _CASES)
async def test_a_read_before_the_tab_is_built_is_shown_once_it_is(
    monkeypatch: pytest.MonkeyPatch, tab: str, size: tuple[int, int]
) -> None:
    """R1, R2: held at every container, the tab ends as it does when the same
    reads reach it built."""
    with monkeypatch.context() as patch:
        held, built = await _held_at(patch, tab, -1, size)
    assert not held
    problems: list[str] = []
    for stop in range(60):
        try:
            with monkeypatch.context() as patch:
                held, text = await _held_at(patch, tab, stop, size)
        except Exception as error:
            problems.append(f"held at container {stop}: {error!r}"[:200])
            continue
        if not held:
            break
        if text != built:
            problems.append(f"held at container {stop}: the screen differs")
    assert not problems, "\n".join(problems)
