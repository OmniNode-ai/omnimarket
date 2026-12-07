# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Six changes that make the onex TUI read as finished (operator 2026-12-05).

After "seems okay but not impressive" the operator picked all six proposals,
and for two of them chose: panels fit their content with side-by-side pairs
ending on one row (amends TB6 and AC78), and a bar at the selected row's left
edge (amends AC25).

Failure modes, each with a case below:
  S1  a panel stretches to the key line around a few lines of content, or the
      two panels of a pair end on different rows.
  S2  the page title row says nothing of the setup: how many providers and
      models, whether delegation is on, how many tasks ran today; or a summary
      that does not fit is cut mid-word instead of dropping whole parts.
  S3  the panel without the keyboard draws its title as brightly as the one
      with it; the selected row has no bar at its left edge, or the bar is not
      the accent, or a row that is not selected has one.
  S4  the Dashboard's week is a line of small figures beside a narrow chart,
      not three tiles (Tasks, Tokens, Saved) above a chart as wide as the panel;
      a roomy window does not draw the numbers large.
  S5  the onex dark theme is not true black (AC10: #000000, panels #0a0a0a).
  S6  a heading inside a panel ("AVAILABLE TO ADD", "Last start") is grey like
      the rows under it instead of the primary colour, bold.
"""

from __future__ import annotations

from typing import cast

import pytest
from rich.color import Color as RichColor
from rich.color_triplet import ColorTriplet
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    app,
    command,
    model_entry,
    offline,
    one,
    screen_lines,
    selection,
    settle,
    start,
    text_in,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    same_colour,
    screen_cells,
    token,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

ROOMY, MIDDLE, SMALL = (180, 46), (100, 30), (80, 24)
PAIRS = {
    "config": ("#providers-panel", "#details-panel"),
    "model": ("#models-panel", "#model-details"),
    "docker": ("#docker-stack", "#docker-about"),
}


async def _open(pilot, page: str) -> None:
    await start(pilot)
    await command(pilot, page)
    await settle(pilot, 14)


def _bold_and_colour(the_app, words: str) -> list[tuple[str | None, bool]]:
    """Each cell of the first place ``words`` is drawn: its colour and weight."""
    for strip in the_app.screen._compositor.render_strips():
        line = "".join(segment.text for segment in strip)
        at = line.find(words)
        if at < 0:
            continue
        cells: list[tuple[str | None, bool]] = []
        for segment in strip:
            colour = segment.style.color if segment.style else None
            hexed = colour.triplet.hex if colour and colour.triplet else None
            bold = bool(segment.style and segment.style.bold)
            cells.extend((hexed, bold) for _ in segment.text)
        return cells[at : at + len(words)]
    raise AssertionError(f"{words!r} is not drawn")


# S1 -------------------------------------------------------------------------


@pytest.mark.parametrize("page", sorted(PAIRS))
@pytest.mark.parametrize("size", [ROOMY, (140, 40)])
async def test_panels_fit_their_content_and_pairs_end_together(page, size) -> None:
    """S1."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot, page)
        left, right = (one(the_app, s).region for s in PAIRS[page])
        hint = one(the_app, "#hint").region
    assert left.bottom == right.bottom, (page, left, right)
    # Amended 2026-12-06 (OMN-26620, screen review R1-13): Docker holds no
    # rows, so its pair fits its content instead of reaching the key line.
    if size == ROOMY and page != "docker":
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 40): every page's
        # panels now reach the row above the key line, as Delegation's do,
        # instead of leaving plain ground under them.
        assert hint.y - left.bottom == 1, (page, left, hint)


# S2 -------------------------------------------------------------------------


def _title_row(the_app) -> str:
    head = one(the_app, "#page-title")
    return screen_lines(the_app)[head.region.bottom - 1]


@pytest.mark.parametrize("page", ["config", "model", "delegation", "docker"])
async def test_the_title_row_summarises_the_setup(page) -> None:
    """S2: the stub setup has 2 providers, one model not working, delegation on
    and 8 + 5 tasks today."""
    the_app = app()
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, page)
        row = _title_row(the_app)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 4): the strip says what it
    # counts: "1 model not working".
    for part in (
        "2 providers",
        "1 model not working",
        "delegation on",
        "13 tasks today",
    ):
        assert part in row, (part, row)
    # Right-aligned: it ends at the title row's right edge.
    assert len(row.rstrip()) >= ROOMY[0] - 2, row


async def test_the_summary_follows_a_models_read_that_lands_late() -> None:
    """S2: a page drawn before the models read lands shows the providers once it
    lands (seen in the 2026-12-05 80x24 walkthrough: the Providers page kept
    "delegation off · 5 tasks today" with no provider count)."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection

    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "docker")
        before = _title_row(the_app)
        the_app._selection = selection()  # the read lands
        await settle(pilot)
        after = _title_row(the_app)
    assert "providers" not in before, before
    assert "2 providers" in after, after


async def test_a_usage_read_with_no_figure_for_today_leaves_the_part_out() -> None:
    """S2: today's counts are optional in the usage model; a read without them
    draws the rest of the summary and does not stop the app (review 2026-12-05)."""

    def no_today():
        return usage().model_copy(update={"handled_today": None, "kept_today": None})

    the_app = app(reading=no_today)
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "docker")
        row = _title_row(the_app)
    assert "delegation on" in row, row
    assert "today" not in row, row


async def test_a_failed_usage_read_takes_the_old_count_away() -> None:
    """S2: after a read fails the title row does not keep the last count while
    the Dashboard says "Not measured" (review 2026-12-05)."""
    reads = {"fail": False}

    def flaky():
        if reads["fail"]:
            raise OSError("history unreadable")
        return usage()

    the_app = app(reading=flaky)
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "docker")
        before = _title_row(the_app)
        reads["fail"] = True
        await the_app._read_usage()
        await settle(pilot)
        after = _title_row(the_app)
    assert "13 tasks today" in before, before
    assert "tasks today" not in after, after


async def test_the_summary_says_what_the_models_tab_state_says() -> None:
    """S2: a model the engine marks "unavailable" reads the same in the title
    row as in the Models section's own state word (review 2026-12-05: the two
    counted it differently)."""

    def odd_one():
        shown = selection()
        entries = tuple(
            e.model_copy(
                update={"status": "unavailable" if e.status == "failed" else e.status}
            )
            for e in shown.entries
        )
        return shown.model_copy(update={"entries": entries})

    the_app = app(chosen=odd_one)
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "docker")
        row = _title_row(the_app)
        word = the_app.section_states()["model"].word
    assert word in row, (word, row)


async def test_the_summary_says_delegation_is_off() -> None:
    """S2, the control."""
    the_app = app(delegation="off")
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "config")
        row = _title_row(the_app)
    assert "delegation off" in row, row
    assert "delegation on" not in row, row


async def test_a_narrow_summary_drops_whole_parts() -> None:
    """S2: at 80 columns the page title and its words stay; summary parts that
    do not fit are left out whole, never cut."""
    the_app = app()
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot, "config")
        row = _title_row(the_app)
    assert row.lstrip().startswith("Providers"), row
    assert "…" not in row, row
    for part in ("providers", "working", "delegation", "today"):
        if part in row:
            whole = {
                "providers": "2 providers",
                # Amended 2026-12-06 (OMN-26620 Amendment 23, item 4).
                "working": "1 model not working",
                "delegation": "delegation on",
                "today": "13 tasks today",
            }[part]
            assert whole in row, (whole, row)


# S3 -------------------------------------------------------------------------


async def test_the_panel_without_the_keyboard_has_a_quiet_title() -> None:
    """S3."""
    the_app = app()
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "config")
        cells = screen_cells(the_app)
        focused = one(the_app, "#providers-panel").region
        other = one(the_app, "#details-panel").region
    edge = cells[focused.y + 1][focused.x]
    assert same_colour(edge.fg, token("onex-dark", "accent")), edge
    title = [
        c
        for c in cells[other.y][other.x + 1 : other.right - 1]
        if c.char.strip() and c.char not in "─╭╮"
    ]
    assert title, cells[other.y]
    muted = token("onex-dark", "muted")
    assert all(same_colour(c.fg, muted) for c in title), title


@pytest.mark.parametrize("page", ["config", "model", "delegation"])
async def test_the_selected_row_has_a_bar_at_its_left_edge(page) -> None:
    """S3: one bar, the accent, on the tinted row only."""
    bar = tui_design().selection.bar
    the_app = app()
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, page)
        if page == "delegation":
            # Its task list has no selected row until the keyboard moves into it.
            one(the_app, "#recent").focus()
            await pilot.press("down")
            await settle(pilot, 6)
        cells = screen_cells(the_app)
    accent = token("onex-dark", "accent")
    barred = [
        (y, x)
        for y, row in enumerate(cells)
        for x, c in enumerate(row)
        if c.char == bar and same_colour(c.fg, accent)
    ]
    assert len(barred) >= 1, page
    for y, x in barred:
        # The bar sits on the tinted row, against the panel's left border.
        assert cells[y][x + 1].bg == cells[y][x].bg, (page, y)
        assert cells[y][x - 1].char in "│ ", (page, y, cells[y][x - 1])
    # Exactly one row of each list carries it.
    assert len({y for y, _ in barred}) == len(barred), barred


# S4 -------------------------------------------------------------------------


@pytest.mark.parametrize("size", [ROOMY, (140, 40)])
async def test_the_week_is_three_tiles_over_a_wide_chart(size) -> None:
    """S4: 42 tasks, 42,000 tokens and $4.12 saved in the stub week."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot, "dashboard")
        tiles = [one(the_app, f"#tile-{name}") for name in ("tasks", "tokens", "saved")]
        titles = [str(tile.border_title) for tile in tiles]
        drawn = [text_in(the_app, tile) for tile in tiles]
        chart = one(the_app, "#week-chart").region
        week = one(the_app, "#week-panel")
    assert titles == ["Tasks", "Tokens", "Saved"], titles
    from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import big_number

    font = tui_design().dashboard.digits
    for value, shown in zip(("42", "42.0k", "$4.12"), drawn, strict=True):
        for row in big_number(value, font):
            assert row.rstrip() in shown, (value, row, shown)
    assert chart.y >= max(t.region.bottom for t in tiles), (chart, tiles)
    assert chart.width >= week.content_region.width - 2, (chart, week.content_region)


async def test_tiles_end_on_one_row_when_saved_is_not_measured() -> None:
    """S4: a figure in words ("Not measured") keeps its tile as tall as the
    large figures beside it (seen in the 2026-12-05 screenshots)."""

    def unpriced():
        shown = usage()
        days = tuple(
            d.model_copy(update={"saved_usd": None, "spent_usd": None})
            for d in shown.days
        )
        return shown.model_copy(update={"days": days})

    the_app = app(reading=unpriced)
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "dashboard")
        tiles = [one(the_app, f"#tile-{name}") for name in ("tasks", "tokens", "saved")]
        bottoms = {tile.region.bottom for tile in tiles}
        saved = text_in(the_app, tiles[2])
    assert len(bottoms) == 1, bottoms
    assert "Not measured" in saved, saved


@pytest.mark.parametrize("size", [SMALL, MIDDLE])
async def test_a_short_window_keeps_the_figures_as_words(size) -> None:
    """S4, the control: under 40 rows the tiles would push the chart off the
    window, so the figures stay words beside it (AC79)."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await _open(pilot, "dashboard")
        shown = "\n".join(screen_lines(the_app))
        tiles = one(the_app, "#week-tiles").display
    assert "42 tasks" in shown, shown
    assert "$4.12 saved" in shown, shown
    assert not tiles


def test_a_count_just_under_a_million_reads_as_millions() -> None:
    """S4: rounding to one place never shows "1000.0k" (review 2026-12-05)."""
    from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import (
        compact_tokens,
    )

    assert compact_tokens(999_950) == "1.0M"
    assert compact_tokens(999_949) == "999.9k"
    assert compact_tokens(950) == "950"


async def test_details_take_their_share_when_the_first_model_arrives() -> None:
    """S1: Models opened with no models, then the first one lands: Details take
    30% of the row, as on a page opened with models (review 2026-12-05)."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection

    the_app = app(chosen=ModelTuiSelection)
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "model")
        page = the_app.screen
        page._selection = selection()
        page._empty_note()
        page._show_selection()
        await settle(pilot, 20)
        row = one(the_app, "#pick").content_region.width
        details = one(the_app, "#model-details").outer_size.width
    assert details == max(39, round(row * 0.3)), (details, row)


def test_every_character_of_a_figure_has_a_large_form() -> None:
    """S4: digits, money and the token units all have a large form of one height."""
    from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import big_number

    font = tui_design().dashboard.digits
    heights = {len(rows) for rows in font.values()}
    assert len(heights) == 1, heights
    for char in "0123456789$.,kM":
        assert char in font, char
    rows = big_number("$4.12", font)
    (height,) = heights
    assert len(rows) == height
    assert len({len(row) for row in rows}) == 1, rows


# S5 -------------------------------------------------------------------------


async def test_the_dark_theme_is_true_black() -> None:
    """S5 (AC10)."""
    the_app = app()
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, "docker")
        theme = the_app.current_theme
        cells = screen_cells(the_app)
        hint = one(the_app, "#hint").region
    assert Color.parse(theme.background).hex6.lower() == "#000000", theme.background
    assert Color.parse(theme.panel).hex6.lower() == "#0a0a0a", theme.panel
    # Plain ground between the panels and the key line is painted black.
    ground = cells[hint.y - 2][ROOMY[0] // 2]
    assert ground.bg, ground
    assert ground.bg.lower() == "#000000", ground


# S6 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("page", "heading"),
    [("config", "AVAILABLE TO ADD"), ("docker", "Last start")],
)
async def test_a_heading_inside_a_panel_is_primary_and_bold(page, heading) -> None:
    """S6."""
    the_app = app()
    async with the_app.run_test(size=ROOMY) as pilot:
        await _open(pilot, page)
        cells = _bold_and_colour(the_app, heading)
    primary = token("onex-dark", "primary")
    inked = [
        (fg, bold)
        for (fg, bold), char in zip(cells, heading, strict=True)
        if char.strip()
    ]
    assert all(same_colour(fg, primary) for fg, _ in inked), (heading, inked)
    assert all(bold for _, bold in inked), (heading, inked)


def _hex_of(colour: RichColor) -> str:
    """The #rrggbb a drawn colour resolves to (a truecolor one always has it)."""
    return cast(ColorTriplet, colour.triplet).hex


# Welcome logo (operator 2026-12-05: "ONE should be in white color and X in blue")


def test_the_welcome_logo_is_one_in_white_and_x_in_blue() -> None:
    """W1: O, N and E in the foreground white; only the X in the primary blue."""
    from rich.style import Style

    from omnimarket.nodes.node_onex_setup_effect.cli_tui import welcome_renderable

    design = tui_design()
    welcome = design.welcome
    text = welcome_renderable(diagram=False)
    styles: list[object] = [None] * len(text.plain)
    for span in text.spans:
        for at in range(span.start, span.end):
            styles[at] = span.style
    wanted = {"O": "foreground", "N": "foreground", "E": "foreground", "X": "primary"}
    first_row_end = text.plain.index("\n")
    at = 0
    for char in welcome.order:
        width = len(welcome.letters[char][0]) * len(welcome.pixel)
        cells = range(at, min(at + width, first_row_end))
        colours = {
            _hex_of(cast(RichColor, Style.parse(str(styles[i])).color)).lower()
            for i in cells
            if text.plain[i].strip() and styles[i]
        }
        assert colours == {token("onex-dark", wanted[char])}, (char, colours)
        at += width + welcome.letter_gap


# Proposals 1-3 (operator 2026-12-05 "Do all") --------------------------------

FAR = "http://gpu-box-far.far-studio.test:8112"
BLOCKS = str.maketrans("", "", "▁▂▃▄▅▆▇█▉▊▋▌▍▎▏▐")


async def test_the_models_list_stays_in_view_on_a_short_window() -> None:
    """P1: at 80x24, down on the last model shows the Details below (R8) as far
    as the selected row can stay on screen; scrolled to the end, the whole list
    went off the top (2026-12-05 walkthrough)."""
    the_app = app()
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot, "model")
        one(the_app, "#models DataTable").focus()
        await settle(pilot)
        for _ in range(4):  # four rows, then one more
            await pilot.press("down")
        await settle(pilot)
        pick = one(the_app, "#pick")
        scrolled = pick.scroll_y
        page = text_in(the_app, pick)
        await pilot.press("down")  # again: the rest of the Details
        await settle(pilot)
        rest = (pick.scroll_y, pick.max_scroll_y)
    assert any("▌" in line for line in page.splitlines()), page  # the selected row
    # Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f12): at 80x24 the
    # Details now start a whole window below (f4, item 2: no frame cut above
    # the key line), so the first down keeps the list where it is and the
    # second shows the Details whole, as pgdn does.
    assert scrolled == 0, scrolled
    assert rest[0] == rest[1] > scrolled, rest


async def test_a_long_address_folds_under_its_value_at_a_dot() -> None:
    """P2: in the 39-column Details a long address folds after a "." or ":"
    and goes on under the value, never cut mid-word at the panel's edge; the
    Order table keeps every column."""

    def far():
        shown = selection()
        first = model_entry(QWEN, provider="local", url=FAR)
        return shown.model_copy(
            update={"entries": (first, *shown.entries[1:]), "first_url": FAR}
        )

    the_app = app(chosen=far)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _open(pilot, "model")
        lines = text_in(the_app, one(the_app, "#model-text")).splitlines()
        table = text_in(the_app, one(the_app, "#models DataTable"))
    at = next(i for i, line in enumerate(lines) if line.lstrip().startswith("Address"))
    start = lines[at].index("gpu-box-far")
    pieces = [lines[at][start:].strip()]
    for line in lines[at + 1 :]:
        if not line.strip() or line[:start].strip():
            break  # a blank line or the next label
        pieces.append(line[start:].strip())
    assert "".join(pieces) == FAR.removeprefix("http://"), pieces
    assert len(pieces) > 1, pieces  # 120 columns is too narrow for one line
    assert all(piece[-1] in ".:/·" for piece in pieces[:-1]), pieces
    assert "Status" in table, table


async def test_not_signed_in_is_read_whole_on_a_short_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P3: at 80x24 the sentence that says how to sign Claude Code in is shown
    whole, as a missing Claude Code's is; the task list gives up a row."""
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus

    the_app = app(delegation="off")

    async def claude_code() -> tuple[str, str]:
        return ("signed_out", "")

    async def status() -> ModelTuiStatus:  # as the 80x24 walkthrough read it
        return ModelTuiStatus(
            model=QWEN,
            models=4,
            delegation="off",
            hooks={"prompt_hook": "installed", "plugin": "off"},
            signed_in=True,
            account="sample.person@example.test",
        )

    monkeypatch.setattr(the_app, "claude_code", claude_code)
    the_app._load_status = status
    async with the_app.run_test(size=SMALL) as pilot:
        await _open(pilot, "delegation")
        await settle(pilot, 20)
        shown = text_in(the_app, one(the_app, "#dsays")).translate(BLOCKS)
    words = " ".join(shown.split())
    assert "Open Claude Code and sign in, then turn this on." in words, words


@pytest.mark.parametrize(
    ("value", "lines"),
    [
        # A name with spaces folds between words, never inside "llama.cpp".
        ("Local Model · llama.cpp", ["Local Model ·", "llama.cpp"]),
        # No space far enough along: the last "." that fits.
        (
            "$0, on gpu-box-far.far-studio.test",
            ["$0, on gpu-box-far.", "far-studio.test"],
        ),
        (
            "gpu-box-far.far-studio.test:8112",
            ["gpu-box-far.", "far-studio.test:8112"],
        ),
        # Short enough: one line, untouched.
        ("66k tokens", ["66k tokens"]),
        # Nothing to fold at: cut at the room.
        ("x" * 30, ["x" * 22, "x" * 8]),
    ],
)
def test_a_value_folds_between_words_before_inside_one(value, lines) -> None:
    """P2: the 22 cells beside a label in the 39-column Details (seen in the
    2026-12-05 screenshot: "llama." / "cpp")."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_page import fold

    assert fold(value, 22) == lines
