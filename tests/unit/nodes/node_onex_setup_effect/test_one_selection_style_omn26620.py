# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC20 and AC21 (OMN-26620): one selection style in every list, a quieter Config tab.

Operator 2026-12-04, on a screenshot of the Config tab: "too bad".

Failure modes:
  SS1  a list fills its selected row, or leaves it without the marker or accent.
  SS2  the selected row repaints a status in the selection's colour.
  SS3  the style is written out per list instead of once.
  CT1  the line under Configured/Available is a thick bar.
  CT2  the provider table sits in a box, or its titles are not muted.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest
from textual.widgets import DataTable, OptionList

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DelegationScreen,
    ModelPickScreen,
    OnexTui,
    ProvidersScreen,
    SetupScreen,
    ThemePickScreen,
    ThemeScreen,
    apply_theme,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    MARKER,
    SIZES,
    THEMES,
    Cell,
    all_in,
    lines_of,
    screen_cells,
    settle,
    span_of,
    text_of,
    token,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _hosted_listing,
    _root,
    _Runner,
    _selected_rows,
    _status,
    _type,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(90)]

_CONFIG_CASES = [(size, theme) for size in SIZES for theme in THEMES]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.handlers.model_catalog import ModelsDevIndex

    index = ModelsDevIndex(
        models={}, fetched_at="2026-12-04T00:00:00+00:00", stale=False, error=None
    )
    monkeypatch.setattr(cli_tui, "_default_index", lambda: index)
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda _base, _models: {})


def _rows_with_a_failure() -> dict[tuple[str, ...], str]:
    """openrouter's last test failed; ollama is set up."""
    rows = _selected_rows(connection=False)
    listed = [json.loads(line) for line in rows[("models", "list")].splitlines()]
    listed[0]["last_test"] = {"model": "qwen/qwen3.8-27b", "status": "failed"}
    rows[("models", "list")] = "\n".join(json.dumps(row) for row in listed)
    return rows


def _app() -> OnexTui:
    from pydantic import SecretStr

    list_models, _ = _hosted_listing()
    return OnexTui(
        root=_root,
        runner=_Runner([], by_command=_rows_with_a_failure()),
        load_status=_status,
        list_models=list_models,
        stored_key=lambda _provider: SecretStr("sk-test-0123456789abcdef"),
    )


@dataclass(frozen=True)
class _Selected:
    """One list's selected row as drawn, and what it must hold."""

    row: list[Cell]
    name: str
    #: The background of the same list where nothing is selected.
    background: str


def _option_row(app: OnexTui, selector: str) -> _Selected:
    box = app.screen.query_one(selector, OptionList)
    rows = lines_of(app, box)
    at = box.highlighted
    assert at is not None
    name = str(box.get_option_at_index(at).prompt).strip().lstrip(f"{MARKER}> ")
    line = next(i for i, row in enumerate(rows) if name in text_of(row))
    other = next(
        i
        for i, row in enumerate(rows)
        if i != line
        and any(
            str(o.prompt).strip().lstrip(f"{MARKER}> ") in text_of(row)
            for o in box.options
        )
    )
    # Inside the list's own frame and scrollbar, where it has them.
    inner = box.scrollable_content_region.x - box.region.x
    end = inner + box.scrollable_content_region.width
    return _Selected(
        rows[line][inner:end], name, span_of(rows[other][inner:end], " ")[0].bg
    )


def _table_row(app: OnexTui, selector: str, name: str) -> _Selected:
    table = app.screen.query_one(selector, DataTable)
    rows = lines_of(app, table)
    line = next(row for row in rows if name in text_of(row))
    # A blank line of the table, under its last row.
    blank = next(row for row in reversed(rows) if not text_of(row[:-2]).strip())
    return _Selected(line[:-1], name, blank[2].bg)


async def _tab(pilot, app, command: str, screen: type) -> None:
    await _type(pilot, command)
    await pilot.press("enter")
    await settle(pilot, 14)
    assert isinstance(app.screen, screen), app.screen


async def _providers(pilot, app) -> _Selected:
    await _tab(pilot, app, "/config", ProvidersScreen)
    app.screen.query_one("#providers", DataTable).focus()
    await settle(pilot)
    return _table_row(app, "#providers", "OpenRouter")


async def _found(pilot, app) -> _Selected:
    await _providers(pilot, app)
    await pilot.press("enter")
    await settle(pilot, 6)
    assert isinstance(app.screen, SetupScreen), app.screen
    await pilot.pause(cli_tui.tui_design().auto_find_seconds + 0.6)
    await settle(pilot, 14)
    app.screen.query_one("#found").focus_rows()
    await settle(pilot)
    return _table_row(app, "#mt-rows", "qwen/qwen3.8-27b")


async def _pick(pilot, app) -> _Selected:
    await _tab(pilot, app, "/model", ModelPickScreen)
    return _table_row(app, "#mt-rows", "qwen/qwen3.8-27b")


async def _agents(pilot, app) -> _Selected:
    await _tab(pilot, app, "/delegation", DelegationScreen)
    row = app.screen.query_one(".agent-row.-current")
    label = row.query_one(".agent-name")
    cells = lines_of(app, row)[label.region.y - row.region.y]
    name = text_of(cells[: label.region.width]).strip().lstrip(f"{MARKER} ")
    other = app.screen.query(".agent-row").last().query_one(".agent-name")
    blank = screen_cells(app)[other.region.y][other.region.x].bg
    return _Selected(cells[: label.region.width], name.split("  ")[0], blank)


async def _theme_picker(pilot, app) -> _Selected:
    app.action_change_theme()
    await settle(pilot)
    assert isinstance(app.screen, ThemePickScreen)
    return _option_row(app, "#themes")


async def _theme_tab(pilot, app) -> _Selected:
    await _type(pilot, "/theme")
    await pilot.press("enter")
    await settle(pilot, 14)
    assert isinstance(app.screen, ThemeScreen), app.screen
    return _option_row(app, "#tlist")


async def _signed_in_box(pilot, app) -> _Selected:
    await app._shortcut("login")
    await settle(pilot, 10)
    return _option_row(app, "#si-choices")


async def _gate(pilot, app) -> _Selected:
    await settle(pilot, 10)
    return _option_row(app, "#gate-choices")


_LISTS: dict[str, Callable[..., Awaitable[_Selected]]] = {
    "providers": _providers,
    "config-models": _found,
    "model-models": _pick,
    "delegation-agents": _agents,
    "theme-picker": _theme_picker,
    "theme-tab": _theme_tab,
    "signed-in": _signed_in_box,
    "gate": _gate,
}


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("which", _LISTS)
async def test_every_list_uses_one_selection_style(
    which: str, theme: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SS1: the marker, the accent on the name, and no fill. The / menu is AC18's."""
    if which == "gate":
        monkeypatch.setattr(cli_tui, "signed_in_account", lambda: None)
    app = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await apply_theme(app, theme)
        await settle(pilot)
        selected = await _LISTS[which](pilot, app)
        line = text_of(selected.row)
        assert line.strip().startswith(f"{MARKER} "), line
        name = span_of(selected.row, selected.name)
        assert all_in(name, token(theme, "accent")), (line, {c.fg for c in name})
        fills = {c.bg for c in selected.row}
        assert fills == {selected.background}, (fills, selected.background, line)


def test_the_selection_style_is_declared_once() -> None:
    """SS3: the design file names the style, and no screen writes its own."""
    from pathlib import Path

    folder = Path(cli_tui.__file__).parent
    assert "\nselection:\n" in (folder / "tui_design.yaml").read_text()
    written = [
        f"{path.name}: {line.strip()}"
        for path in sorted(folder.glob("cli_*.py"))
        if path.name != "cli_selection.py"
        for line in path.read_text().splitlines()
        if "option-list--option-highlighted" in line or "datatable--cursor" in line
    ]
    assert not written, written


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize(
    ("which", "status"),
    [("providers", "last test failed"), ("model-models", "not working")],
)
async def test_selected_row_keeps_status_colour(
    which: str, status: str, theme: str
) -> None:
    """SS2: the error colour stays, as text on the list's own background."""
    app = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await apply_theme(app, theme)
        await settle(pilot)
        selected = await _LISTS[which](pilot, app)
        said = span_of(selected.row, status)
        assert all_in(said, token(theme, "error")), said
        assert {c.bg for c in said} == {selected.background}, said
        assert MARKER in text_of(selected.row), text_of(selected.row)


@pytest.mark.parametrize("theme", THEMES)
async def test_the_marker_moves_with_the_selection(theme: str) -> None:
    """SS1: one marked row, and it is the one the cursor is on."""
    app = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        await settle(pilot)
        await apply_theme(app, theme)
        await settle(pilot)
        await _providers(pilot, app)
        table = app.screen.query_one("#providers", DataTable)
        for expected in ("OpenRouter", "Ollama"):
            marked = [text_of(r) for r in lines_of(app, table) if MARKER in text_of(r)]
            assert len(marked) == 1, marked
            assert expected.lower() in marked[0].lower(), marked
            await pilot.press("down")
            await settle(pilot)


async def _config_screen(pilot, app, theme: str) -> ProvidersScreen:
    await settle(pilot)
    await apply_theme(app, theme)
    await settle(pilot)
    await _tab(pilot, app, "/config", ProvidersScreen)
    return app.screen


@pytest.mark.parametrize(("size", "theme"), _CONFIG_CASES)
async def test_config_tab_rule_is_thin(size: tuple[int, int], theme: str) -> None:
    """CT1: one thin line in the theme's border colour."""
    app = _app()
    async with app.run_test(size=size) as pilot:
        screen = await _config_screen(pilot, app, theme)
        views = screen.query_one("#views")
        rows = lines_of(app, views)
        labels = next(i for i, r in enumerate(rows) if "Configured" in text_of(r))
        rule = rows[labels + 1]
        assert set(text_of(rule)) == {"─"}, text_of(rule)
        assert all_in(rule, token(theme, "border")), {c.fg for c in rule}
        assert len(rows) == labels + 2, [text_of(r) for r in rows]


@pytest.mark.parametrize(("size", "theme"), _CONFIG_CASES)
async def test_provider_table_has_no_box(size: tuple[int, int], theme: str) -> None:
    """CT2: nothing frames the table, and its titles are muted."""
    app = _app()
    async with app.run_test(size=size) as pilot:
        screen = await _config_screen(pilot, app, theme)
        for selector in ("#providers-box", "#providers"):
            styles = screen.query_one(selector).styles
            edges = (
                styles.border_top[0],
                styles.border_bottom[0],
                styles.border_left[0],
                styles.border_right[0],
            )
            assert set(edges) <= {"", "none", "hidden"}, (selector, edges)
        head = screen.query_one("#providers-head")
        titles = lines_of(app, head)[0]
        for word in ("Provider", "Status"):
            said = span_of(titles, word)
            assert all_in(said, token(theme, "muted")), (word, said)
        table = screen.query_one("#providers", DataTable)
        left = screen_cells(app)[table.region.y][table.region.x - 1].char
        assert not left.strip(), left
