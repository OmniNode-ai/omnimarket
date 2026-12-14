# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 35 (AC147): ? opens one keys window
everywhere, "Keys · <page>", the current page first; every key a page binds
is in its footer or in the window.

Failure modes:
  K35a  ? on the start screen prints /help into the scrollback, while ? on a
        page opens a window: two behaviours for one key.
  K35b  the window lists every page with the current page third, so the keys
        that work here need a scroll at 80x24.
  K35c  one group "Delegation and Dashboard" says enter opens the dashboard in
        a browser, wrong on Delegation; "/settings" is listed as a key.
  K35d  a key a page binds (Models d, Docker r) is in neither its footer nor
        the window's "This page".
"""

from __future__ import annotations

import inspect

import pytest
from textual.binding import Binding
from textual.pilot import Pilot
from textual.widgets import Collapsible

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiKeyGroup,
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

#: page command -> (the page's TAB, its screen class name).
PAGES = {
    "config": ("config", "ProvidersScreen"),
    "model": ("model", "ModelPickScreen"),
    "delegation": ("delegation", "DelegationScreen"),
    "dashboard": ("dashboard", "DashboardScreen"),
    "docker": ("docker", "DockerScreen"),
    "settings": ("settings", "SettingsScreen"),
    "resume": ("resume", "ResumeScreen"),
    "theme": ("themes", "ThemeScreen"),
}
_LABELS = {
    "question_mark": "?",
    "escape": "esc",
    "pagedown": "pgdn",
    "pageup": "pgup",
    "up": "↑↓",
    "down": "↑↓",
    "shift+tab": "tab",
    "alt+up": "alt+↑↓",
    "alt+down": "alt+↑↓",
}


def _group(page: str) -> ModelTuiKeyGroup:
    return next(g for g in tui_design().keys if g.page == page)


def _title(tab: str) -> str:
    words = tui_design().words
    name = words["keys_page_main"] if tab == "main" else cli_tui._page_title(tab)
    return words["keys_title_page"].format(page=name)


async def _open_keys(pilot: Pilot[int], the_app: cli_tui.OnexTui, page: str) -> None:
    if page != "main":
        await command(pilot, page)
    await pilot.press("question_mark")
    await settle(pilot, 10)
    assert type(the_app.screen).__name__ == "KeysScreen", the_app.screen


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
@pytest.mark.parametrize("page", ["main", *PAGES])
async def test_one_keys_window_with_this_page_first(
    page: str, size: tuple[int, int]
) -> None:
    """K35a, K35b."""
    words = tui_design().words
    tab = "main" if page == "main" else PAGES[page][0]
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await _open_keys(pilot, the_app, page)
        panel = the_app.screen.query_one("#keys-panel")
        assert str(panel.border_title) == _title(tab), panel.border_title
        shown = text_in(the_app, panel)
        lines = [ln.strip(" │") for ln in shown.splitlines()[1:]]
        first = next(ln for ln in lines if ln.strip())
        # First, at the left (a wide window sets Everywhere beside it).
        assert first.split("  ")[0].strip() == words["keys_this_page"], lines
        # Every row of this page's keys is in sight without a scroll.
        for key, said in _group(tab).rows:
            assert any(key in ln and said in ln for ln in lines), (key, said, lines)
        others = list(the_app.screen.query(Collapsible))
        assert others
        assert all(c.collapsed for c in others), others
        titles = {str(c.title) for c in others}
        mine = _group(tab).title
        assert mine not in titles
        assert {
            g.title for g in tui_design().keys if g.page not in ("", "main", tab)
        } <= titles


def test_keys_groups_say_true_things() -> None:
    """K35c."""
    groups = {g.title: g for g in tui_design().keys}
    assert "Delegation and Dashboard" not in groups
    delegation = _group("delegation")
    dashboard = _group("dashboard")
    assert delegation is not dashboard
    assert not any("dashboard" in said for _, said in delegation.rows), delegation.rows
    assert all(
        not key.startswith("/settings") for g in groups.values() for key, _ in g.rows
    )


def _own_bindings(cls: type) -> dict[str, set[str]]:
    """The keys onex itself binds on ``cls``, by action."""
    by_action: dict[str, set[str]] = {}
    for base in inspect.getmro(cls):
        if not base.__module__.startswith("omnimarket"):
            continue
        for binding in base.__dict__.get("BINDINGS", []):
            if not isinstance(binding, Binding):
                continue
            keys = {_LABELS.get(k, k) for k in binding.key.split(",")}
            by_action.setdefault(binding.action, set()).update(keys)
    return by_action


def _footer_words(tab: str) -> str:
    words = tui_design().words
    return " ".join(v for k, v in words.items() if k.startswith(f"hint_{tab}"))


@pytest.mark.parametrize("page", [*PAGES, "main"])
def test_every_bound_key_is_in_its_footer_or_this_page(page: str) -> None:
    """K35d: over the real BINDINGS and the words."""
    if page == "main":
        tab, classes = "main", [cli_tui.OnexTui, cli_tui.PromptInput]
        footer = " ".join(
            f"{k.label} {k.words}" for k in tui_design().footer.screens["main"].keys
        )
    else:
        tab, name = PAGES[page]
        classes = [getattr(cli_tui, name)]
        footer = _footer_words(tab)
    listed = {
        part
        for group in (_group(tab), *[g for g in tui_design().keys if not g.page])
        for key, _ in group.rows
        for part in key.split()
    }
    shown = set(footer.split()) | listed
    missing = []
    for cls in classes:
        for action, keys in _own_bindings(cls).items():
            if not keys & shown:
                missing.append((cls.__name__, action, sorted(keys)))
    assert not missing, missing


@pytest.mark.parametrize(
    ("hint", "part"),
    [
        ("hint_model", "d details"),
        ("hint_docker_stopped", "r refresh"),
        ("hint_docker_running", "r refresh"),
    ],
)
def test_models_d_and_docker_r_are_in_their_footers(hint: str, part: str) -> None:
    """K35d: the two keys the brief names, in the footer itself."""
    words = tui_design().words
    assert part in words[hint].split(words["hint_separator"]), words[hint]


async def test_question_mark_on_the_start_screen_opens_the_window() -> None:
    """K35a: not /help written into the scrollback."""
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        before = len(the_app._main().query_one("#output").blocks)
        await _open_keys(pilot, the_app, "main")
        assert len(the_app._main().query_one("#output").blocks) == before
