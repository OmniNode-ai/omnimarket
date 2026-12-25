# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Independent screen review 2026-12-06 (OMN-26620), items R1-13, R1-09,
R1-14, R1-15 and R1-18.

Failure modes, each with a case below:
  E1  (R1-13) a page with no rows stretches its panels to the key line, so
      one sentence sits in a frame twenty or thirty rows tall.
  E2  (R1-13) the empty-state line is pushed to the panel's left edge
      instead of being centred in it.
  E3  (R1-13) the Models key line offers keys that act on rows (make 1st,
      test, remove, details) while there are no rows.
  D1  (R1-09) a dialog's ground is lighter than the dimmed page around it,
      so a solid rectangle frames the dialog and cuts the rows under it.
  D2  (R1-09) a dialog reaches the page's own frame, doubling it at the
      edges: at 80x24 it must leave a margin of at least three cells.
  P1  (R1-14) a provider list longer than its panel gives no cue that more
      rows are below; P2 a list that fits shows a cue or a scrollbar.
  B1  (R1-15) a tile's big digits touch its title; their last row is half
      blocks, so one blank row above them centres the figure.
  B2  (R1-15) the "Saved =" legend sits on the row right under the weekday
      labels.
  B3  (R1-15) "By model" says the usage could not be read when only the
      all-time metering read failed and the week, read from the same store,
      has per-model rows to show.
  C1  (R1-18) two columns of Recent tasks stand one space apart ("Status
      Cost"), or the columns bunch at the left instead of spreading across
      the panel with the task taking the spare width.
"""

from __future__ import annotations

import io

import pytest
from rich.console import Console

from omnimarket.models.model_local_server import ModelFoundServer
from omnimarket.nodes.node_model_setup_effect.handlers import local_server_search
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_shell import Panel
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    Backend,
    app,
    command,
    no_usage,
    offline,
    one,
    screen_lines,
    settle,
    start,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WIDE, SMALL = (120, 40), (80, 24)


def _empty() -> ModelTuiSelection:
    return ModelTuiSelection(entries=(), first=None, first_url=None)


async def _open(pilot, page: str, theme: str = "onex-dark") -> None:
    await start(pilot, theme)
    await command(pilot, page)
    await settle(pilot, 14)


def _grounds(the_app, y: int) -> list[str | None]:
    """The background colour of every cell of row ``y``."""
    strip = the_app.screen._compositor.render_strips()[y]
    cells: list[str | None] = []
    for segment in strip:
        colour = segment.style.bgcolor if segment.style else None
        hexed = colour.triplet.hex if colour and colour.triplet else None
        cells.extend(hexed for _ in segment.text)
    return cells


def _drawn(widget) -> str:
    """What a Static holds, as text, whether or not it is scrolled into view."""
    console = Console(width=110, record=True, file=io.StringIO())
    source = getattr(widget, "content", None)
    console.print(widget.render() if source is None else source)
    return console.export_text()


def _shown_panels(the_app) -> list:
    return [
        p
        for p in the_app.screen.query(Panel)
        if p.display and p.region.area and p.region.y > 3
    ]


# E1 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "page", ["config", "model", "delegation", "dashboard", "docker", "settings"]
)
async def test_an_empty_page_fits_its_panels_to_their_content(page) -> None:
    """E1: no panel reaches the row above the key line around a few lines."""
    the_app = app(chosen=_empty, reading=no_usage, delegation="off")
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, page)
        hint = one(the_app, "#hint").region
        lowest = max(p.region.bottom for p in _shown_panels(the_app))
    assert lowest < hint.y - 3, (page, lowest, hint)


async def test_a_page_with_rows_still_reaches_the_key_line() -> None:
    """E1, the other side: Models with rows keeps Amendment 23 item 40."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, "model")
        hint = one(the_app, "#hint").region
        lowest = max(p.region.bottom for p in _shown_panels(the_app))
    assert lowest == hint.y - 1, (lowest, hint)


# E2 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("page", "words"),
    [
        ("model", "No models yet"),
        ("delegation", "No past tasks yet"),
        ("dashboard", "No tasks yet"),
    ],
)
async def test_the_empty_state_line_is_centred(page, words) -> None:
    """E2."""
    the_app = app(chosen=_empty, reading=no_usage, delegation="off")
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, page)
        rows = [ln for ln in screen_lines(the_app) if words in ln]
        assert rows, (page, screen_lines(the_app))
        row = rows[-1]
        frame = [x for x, ch in enumerate(row) if ch in "│"]
        at = row.index(words)
        text_end = len(row[at:].split("  ")[0]) + at
        left = [x for x in frame if x < at][-1]
        right = next(x for x in frame if x > text_end)
    assert abs((at - left) - (right - text_end)) <= 2, (page, row)


# E3 -------------------------------------------------------------------------


async def test_models_key_line_has_no_row_keys_without_rows() -> None:
    """E3."""
    the_app = app(chosen=_empty, reading=no_usage, delegation="off")
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, "model")
        hint = screen_lines(the_app)[one(the_app, "#hint").region.y]
    for keys in ("make 1st", "t test", "x remove", "d details"):
        assert keys not in hint, hint
    assert "esc back" in hint, hint


# D1, D2 ---------------------------------------------------------------------


async def _dialog(pilot, which: str, theme: str):
    await _open(pilot, "config", theme)
    await pilot.press("enter" if which == "add" else "x")
    await settle(pilot, 10)


@pytest.mark.parametrize("which", ["add", "remove"])
@pytest.mark.parametrize("size", [WIDE, SMALL])
@pytest.mark.parametrize("theme", ["onex-dark", "onex-light"])
async def test_a_dialog_stands_on_the_dimmed_page_with_a_margin(
    which, size, theme
) -> None:
    """D1, D2."""
    the_app = app(chosen=_empty, reading=no_usage) if which == "add" else app()
    async with the_app.run_test(size=size) as pilot:
        await _dialog(pilot, which, theme)
        box = one(the_app, "#ks-box" if which == "add" else "#rm-box").region
        middle = box.y + box.height // 2
        grounds = _grounds(the_app, middle)
        # The screen's edge column is the dimmed page's own ground.
        page_ground = grounds[0]
        box_edge = grounds[box.x]
        inside = grounds[box.x + 3]
    assert box_edge == page_ground, (box_edge, page_ground)
    assert inside == page_ground, (inside, page_ground)
    width = size[0]
    assert box.x >= 3, (box, size)
    assert box.right <= width - 3, (box, size)


# P1, P2 ---------------------------------------------------------------------


async def test_a_list_longer_than_its_panel_says_more_are_below(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1: more to add at 80x24 than the panel can show.

    Amended 2026-12-23 (OMN-26620 AC190, AC192): the ten providers fit now, with four
    model servers of this computer before them too, so eight stand there."""
    found = tuple(
        ModelFoundServer(
            name=f"Server {n}", base_url=f"http://127.0.0.1:900{n}", models=("m",)
        )
        for n in range(8)
    )
    monkeypatch.setattr(local_server_search, "find_local_servers", lambda **_: found)
    the_app = app(chosen=_empty, reading=no_usage)
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot, "config")
        panel = one(the_app, "#providers-panel")
        cue = str(panel.border_subtitle or "")
        bottom = screen_lines(the_app)[panel.region.bottom - 1]
    assert "more" in cue, cue
    assert any(ch.isdigit() for ch in cue), cue
    assert cue.strip() in bottom, bottom


async def test_a_list_that_fits_has_no_cue_and_no_scrollbar() -> None:
    """P2: two providers at 120x40."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, "config")
        panel = one(the_app, "#providers-panel")
        rows = one(the_app, "#providers")
        cue = str(panel.border_subtitle or "")
        bar = rows.show_vertical_scrollbar and rows.max_scroll_y > 0
    assert not cue, cue
    assert not bar


# B1, B2, B3 -----------------------------------------------------------------


async def test_big_digits_have_a_blank_row_above_them() -> None:
    """B1."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, "dashboard")
        lines = screen_lines(the_app)
        tile = one(the_app, "#tile-tasks").region
        inner = [
            lines[y][tile.x + 1 : tile.right - 1] for y in range(tile.y, tile.bottom)
        ]
    body = inner[1:-1]  # inside the top and bottom border
    # A blank row above; the digits' last row is half blocks, the space below.
    assert len(body) == 4, inner
    assert not body[0].strip(), inner
    assert all(row.strip() for row in body[1:]), inner
    assert set(body[-1].strip()) <= set("▀ "), inner


async def test_the_saved_legend_has_a_blank_row_above_it() -> None:
    """B2."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, "dashboard")
        lines = screen_lines(the_app)
    at = next(y for y, ln in enumerate(lines) if "Saved =" in ln)
    assert not lines[at - 1].strip(" │"), lines[at - 2 : at + 1]


async def test_by_model_shows_the_week_when_only_metering_failed() -> None:
    """B3: the week read; `onex metering --json` failed."""
    the_app = app(Backend(fail=(("metering",),)))
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, "dashboard")
        await settle(pilot, 20)
        note = _drawn(one(the_app, "#usage-note"))
        models = _drawn(one(the_app, "#usage-models"))
    assert cli_tui._say("problem_metering") not in note, note
    assert QWEN in models, models
    # The week's totals are the tiles above: no all-time row is claimed.
    assert cli_tui._say("usage_all_time") not in models, models


async def test_by_model_says_it_could_not_read_when_nothing_read() -> None:
    """B3, the other side: no week and metering failed, on /metering."""
    the_app = app(Backend(fail=(("metering",),)), reading=no_usage)
    async with the_app.run_test(size=WIDE) as pilot:
        await _open(pilot, "dashboard")
        screen = the_app.screen
        screen.focus_usage = True
        screen._metering = "failed"
        screen._show_metering()
        await settle(pilot, 6)
        text = "\n".join(screen_lines(the_app))
    assert cli_tui._say("problem_metering") in text, text


# C1 -------------------------------------------------------------------------


@pytest.mark.parametrize("size", [WIDE, (200, 50)])
async def test_recent_columns_spread_with_two_spaces_between(size) -> None:
    """C1."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot, "delegation")
        lines = screen_lines(the_app)
        panel = one(the_app, "#recent-panel").region
    head = next(ln for ln in lines if "Status" in ln and "Cost" in ln)
    status = head.index("Status")
    assert head.index("Cost") - (status + len("Status")) >= 2, head
    model = head.index("Model")
    assert model - head.rstrip(" │").index("Task") > 20, head
    row = next(ln for ln in lines if "add a function and its check" in ln)
    end = len(row.rstrip(" │▌"))
    # The cost column ends at the panel's inner edge: the columns spread.
    assert end >= panel.right - 4, (row, panel)
    words = row.rstrip(" │▌").split("  ")
    assert QWEN in row, row
    assert row.rstrip(" │▌")[-1] == "-", row
    assert len([w for w in words if w.strip()]) >= 4, row
