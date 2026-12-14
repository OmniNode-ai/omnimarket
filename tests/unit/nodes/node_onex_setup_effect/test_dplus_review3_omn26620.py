# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Review 3 of the D+ pages against the pictures (OMN-26620).

Failure modes, one group each:
  T1  the Delegation panel promises every prompt goes to a model.
  T2  the fallback shown is not the model delegation would try next.
  T3  a right-hand panel stops short of the right edge.
  T4  the 80x24 Models panel has a spare row.
  T5  a Config Details line wraps to the panel's edge; a search prompt the
      picture does not have.
  T6  weight, alignment and colour differences.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    AION2,
    AION3,
    GEMINI,
    QWEN,
    app,
    command,
    offline,
    one,
    panels,
    screen_lines,
    screen_text,
    start,
    text_in,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    all_in,
    contrast,
    lines_of,
    span_of,
    text_of,
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

WIDE, NARROW = (140, 40), (80, 24)


def _rows(the_app: Any, widget: Any) -> list[str]:
    region = widget.region
    return [
        line[region.x : region.right]
        for line in screen_lines(the_app)[region.y : region.bottom]
    ]


def _weights(the_app: Any, words: str, within: Any) -> list[bool]:
    """Whether each cell of ``words``, as drawn inside ``within``, is bold."""
    region = within.region
    strips = the_app.screen._compositor.render_strips()
    for y in range(region.y, region.bottom):
        cells = [
            (char, bool(segment.style and segment.style.bold))
            for segment in strips[y]
            for char in segment.text
        ][region.x : region.right]
        at = "".join(c for c, _ in cells).find(words)
        if at >= 0:
            return [bold for _, bold in cells[at : at + len(words)]]
    raise AssertionError(f"{words!r} is not drawn:\n{screen_text(the_app)}")


def _bold(the_app: Any, words: str, within: Any) -> bool:
    return all(_weights(the_app, words, within))


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_delegation_says_what_turning_it_on_does(
    size: tuple[int, int],
) -> None:
    """T1: OMN-23413, the hook decides and only self-contained tasks go out."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        panel = panels(the_app)["Claude Code"]
        # AC76 allows the explanation to wrap beside Today. On a short window
        # it scrolls, with the switch focused, so that the spacing stays.
        said = " ".join(text_in(the_app, one(the_app, "#dsays")).split())
        if size[1] == 24:
            await pilot.press("pagedown")
            await pilot.pause()
            said += " " + " ".join(text_in(the_app, one(the_app, "#dsays")).split())
        assert "Delegation is on" in said, said
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
        assert (
            "Claude Code sends tasks to your models through the onex plugin." in said
        ), said
        assert "Small, clear tasks go to your models." not in said, said
        assert "Planning and review stay in Claude." not in said, said
        assert "your models first" not in said, said
        assert panel.region.bottom == panels(the_app)["Today"].region.bottom


async def _chain(size: tuple[int, int], order: tuple[str, ...]) -> str:
    shown = usage().model_copy(update={"order": order})
    the_app = app(reading=lambda: shown)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        return text_in(the_app, panels(the_app)["Claude Code"])


async def test_only_the_first_routed_model_is_named() -> None:
    """T2: the order delegation reports, not the table's."""
    said = await _chain(WIDE, (QWEN, GEMINI))
    # AC76 puts the remaining order on Models.
    assert f"Tasks try {QWEN} first." in said, said
    assert "gemini-3-flash" not in said, said
    assert "aion-3.0" not in said, said


async def test_no_fallback_when_delegation_has_no_next_model() -> None:
    """T2: a key whose test failed is dropped whole; none of its models shows."""
    said = await _chain(WIDE, (QWEN,))
    assert "if it fails" not in said, said
    for model in (AION2, AION3, GEMINI):
        assert model.rsplit("/", 1)[-1] not in said, said


def test_the_usage_reader_takes_delegations_own_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T2: the order comes from ``selected_model_routes``, never rebuilt."""
    from omnimarket.handlers import delegation_first_choice
    from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage

    # OMN-26620 AC73: the reading keeps each route's backend and endpoint too.
    routes = tuple(
        SimpleNamespace(model_id=m, backend_id="b", endpoint_ref="")
        for m in (QWEN, AION3, GEMINI)
    )

    def ordered(task_type: str, db_path: Path | None = None) -> tuple[Any, ...]:
        del task_type, db_path
        return routes

    monkeypatch.setattr(delegation_first_choice, "selected_model_routes", ordered)
    read = read_usage(tmp_path / "delegation.sqlite")
    assert read.order == (QWEN, AION3, GEMINI)


@pytest.mark.parametrize(
    ("page", "size", "titles"),
    [
        ("config", WIDE, ("OpenRouter",)),  # AC68: titled by the provider
        ("model", WIDE, (QWEN,)),  # AC73: named for its model
        ("delegation", WIDE, ("Today", "Recent tasks")),
        ("dashboard", WIDE, ("Cloud", "Last 7 days")),
        ("model", NARROW, ("Order", QWEN)),
        ("delegation", NARROW, ("Today", "Recent tasks")),
    ],
)
async def test_panels_reach_the_right_edge(
    page: str, size: tuple[int, int], titles: tuple[str, ...]
) -> None:
    """T3."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, page)
        for title in titles:
            region = panels(the_app)[title].region
            assert region.right == size[0], (title, region)


async def test_narrow_models_panel_has_no_spare_row() -> None:
    """T4: picture 03-model-80x24."""
    the_app = app()
    async with the_app.run_test(size=NARROW) as pilot:
        await start(pilot)
        await command(pilot, "model")
        models, details = panels(the_app)["Order"], panels(the_app)[QWEN]
        # AC73, AC79: four models, the titles, the line, the group heading with
        # its blank rows, and the space inside the border.
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 36): at 80x24 the
        # blank rows around the group heading go, so the whole list shows.
        # Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f12): f4's item 2
        # wins over the old height of 11. Order now reaches the row above the
        # key line and the Details start below the fold, so no frame is cut.
        # The list itself keeps no blank rows around the group heading.
        rows = _rows(the_app, models)
        heading = next(i for i, row in enumerate(rows) if "SKIPPED" in row.upper())
        assert rows[heading - 1].strip("│ "), rows
        assert rows[heading + 1].strip("│ "), rows
        assert models.region.bottom == NARROW[1] - 2, models.region
        assert details.region.y == models.region.bottom + 1, details.region


async def test_a_failing_model_is_named_on_its_own_line() -> None:
    """T5."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        # AC68: the Details are titled by the provider and name the model.
        rows = _rows(the_app, panels(the_app)["OpenRouter"])
        assert any("aion-2.0: " in row for row in rows), rows
        assert "Type to search" not in screen_text(the_app)


async def test_typed_search_still_shows() -> None:
    """T5: the row stays; what is typed appears in it."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        await pilot.press("g", "r", "o")
        for _ in range(6):
            await pilot.pause()
        # AC68: the list panel is "Your providers".
        assert "gro" in text_in(the_app, panels(the_app)["Your providers"])


async def test_config_bolds_the_name_and_the_keys() -> None:
    """T6."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        table = one(the_app, "#providers")
        assert _bold(the_app, "OpenRouter", table)
        # AC68: the status is Ready or what is wrong, never "key saved".
        assert not _bold(the_app, "not working", table)
        assert not _bold(the_app, "3 models", table)
        # AC68: the Details' one key line is the fix for a failing model.
        drawn = _weights(the_app, "t test again", panels(the_app)["OpenRouter"])
        assert drawn[0], drawn  # the key
        assert not any(drawn[2:]), drawn  # what it does


async def test_config_lists_a_keys_models_as_the_model_page_does() -> None:
    """T6: both pages use the selection's order."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "config")
        config = text_in(the_app, panels(the_app)["OpenRouter"])
        await pilot.press("tab")  # to the Model page
        for _ in range(100):  # wait for the page, not a fixed time
            await pilot.pause(0.05)
            shown = panels(the_app).get("Order")
            model = text_in(the_app, shown) if shown is not None else ""
            if all(n.rsplit("/", 1)[-1] in model for n in (AION2, AION3, GEMINI)):
                break
    # AC68: the Providers Details leave out the maker's prefix, and name a
    # failing model once more above the list.
    listed = config[config.index("Models") :]
    at = [listed.index(n.rsplit("/", 1)[-1]) for n in (AION2, AION3, GEMINI)]
    assert at == sorted(at), config
    # AC73: Models is delegation's order, the failing one skipped to the end.
    at = [model.index(name.rsplit("/", 1)[-1]) for name in (AION3, GEMINI, AION2)]
    assert at == sorted(at), model


async def test_delegation_weights_and_places_as_the_picture() -> None:
    """T6."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        # AC76 moves the week to Dashboard and keeps the switch state prominent.
        assert _bold(the_app, "Delegation is on", panels(the_app)["Claude Code"])
        today = text_in(the_app, panels(the_app)["Today"])
        assert "$0.79 saved" in today
        assert "$4.12 saved" not in today


@pytest.mark.parametrize("size", [WIDE, NARROW])
async def test_recent_tasks_line_up_under_their_heading(size: tuple[int, int]) -> None:
    """T6."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        # AC76 gives the tasks their own border and AC79 fixes its inset.
        rows = _rows(the_app, panels(the_app)["Recent tasks"])
        assert "Recent tasks" in rows[0]
        # Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f12): f11 moved the
        # column names from the border into their own row (#recent-head), so
        # the first task is one row lower, and each name sits over its column.
        head, first = rows[2], rows[3]
        assert first.index("16:38") == 3, rows
        for name, cell in (("Task", "add a"), ("Model", "Qwen"), ("Status", "✓ Done")):
            assert head.index(name) == first.index(cell), (name, head, first)


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light"])
async def test_tab_names_are_drawn_in_the_text_colour(theme: str) -> None:
    """T6, changed by amendments 8 and 10: a tab you are not on is in the muted colour,
    and that colour still reads at least 4.5:1 on the theme's own ground."""
    the_app = app()
    async with the_app.run_test(size=WIDE) as pilot:
        await start(pilot, theme)
        await command(pilot, "config")
        row = lines_of(the_app, one(the_app, "#tab-dashboard"))[1]
        said = span_of(row, "Dashboard")
        assert all_in(said, token(theme, "muted")), (text_of(row), said)
        assert contrast(token(theme, "muted"), token(theme, "background")) >= 4.5
