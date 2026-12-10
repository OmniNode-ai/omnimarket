# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Theme at 80x24 and Resume spacing at all sizes (OMN-26620).

Terminal walkthrough section 6 (c9008873):
  (a) Theme at 80x24: the left border closes on row 21 and the right preview
      stops on that same row without its bottom padding or closing border.
  (b) Resume at all sizes: the Past tasks border sits right under the page
      heading, the search prompt right under that border, and an opened task
      puts its date line against the top border.

Failure modes:
  LF1  Theme's preview frame fails to close its bottom border or loses its
       bottom padding row at 80x24 (or differs in bottom row from #tlist).
  LF2  Resume lacks one blank row between the page heading and Past tasks,
       between Past tasks' top border and the search prompt, or above the hint.
  LF3  an opened task in Resume puts its date line directly against the top
       border of Past tasks instead of leaving one blank row and two columns.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    screen_lines,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SWATCHES = ("primary", "secondary", "accent", "success", "warning", "error")


def _seed_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_history

    db_path = tmp_path / "onex" / "delegation.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as db:
        db.execute(
            "create table delegation_events (correlation_id text, created_at text,"
            " prompt_text text, response_text text, model_name text,"
            " delegated_to text, terminal_failure_cause text, data_source text,"
            " modelled_savings_usd real, savings_measurement text)"
        )
        db.execute(
            "insert into delegation_events values (?,?,?,?,?,?,?,?,?,?)",
            (
                "run-1",
                "2026-12-05T02:09:00+00:00",
                "Walk task 1",
                "Saved reply 1",
                "Local-8-27B",
                "local",
                None,
                "real",
                0.03,
                "measured",
            ),
        )
    monkeypatch.setattr(cli_history, "history_path", lambda: db_path)


def _assert_theme_frames(the_app, size: tuple[int, int]) -> None:
    lines = screen_lines(the_app)
    head = one(the_app, "#page-title").region
    tlist = one(the_app, "#tlist")
    tpreview = one(the_app, "#tpreview")
    hint = one(the_app, "#hint").region

    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 40): below 30 rows
    # there is no blank row under the title.
    gap = 1 if size[1] >= 30 else 0
    assert tpreview.region.y == head.bottom + gap, (size, head, tpreview.region)
    if gap:
        assert not lines[head.bottom].strip(), (size, lines[head.bottom])
    assert tlist.region.bottom == tpreview.region.bottom, (
        size,
        tlist.region,
        tpreview.region,
    )
    assert tpreview.region.bottom == hint.y - 1, (size, tpreview.region, hint)
    assert not lines[hint.y - 1].strip(), (size, lines[hint.y - 1])

    list_lines = text_in(the_app, tlist).splitlines()
    assert list_lines[0].startswith("\u256d"), (size, list_lines[0])
    assert list_lines[0].endswith("\u256e"), (size, list_lines[0])
    assert list_lines[-1].startswith("\u2570"), (size, list_lines[-1])
    assert list_lines[-1].endswith("\u256f"), (size, list_lines[-1])

    preview_lines = text_in(the_app, tpreview).splitlines()
    assert preview_lines[0].startswith("\u256d"), (size, preview_lines[0])
    assert preview_lines[0].endswith("\u256e"), (size, preview_lines[0])
    assert preview_lines[-1].startswith("\u2570"), (size, preview_lines[-1])
    assert preview_lines[-1].endswith("\u256f"), (size, preview_lines[-1])
    assert not preview_lines[1].strip("\u2502 "), (size, preview_lines[:3])
    assert not preview_lines[-2].strip("\u2502 "), (size, preview_lines[-3:])
    joined = "\n".join(preview_lines)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 44): the preview shows
    # rows as the pages draw them and one unnamed strip of swatches, not a
    # list of named swatches.
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    words = tui_design().words
    for word in (words["model_row_ready"], words["model_row_failed"], "esc back"):
        assert word in joined, (size, word, preview_lines)
    assert "██" in joined, (size, preview_lines)


@pytest.mark.parametrize("size", [(80, 24), (100, 30)])
async def test_theme_frames_close_whole_at_80x24_and_100x30(
    size: tuple[int, int],
) -> None:
    """LF1: Theme's list and preview frames both close whole with bottom padding."""
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "theme")
        _assert_theme_frames(the_app, size)
        await pilot.press("down")
        await settle(pilot, 6)
        _assert_theme_frames(the_app, size)


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (140, 40)])
async def test_resume_list_and_search_have_one_line_spacing(
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LF2: Resume spaces head->panel, top border->search, bottom border->hint."""
    _seed_history(tmp_path, monkeypatch)
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        lines = screen_lines(the_app)
        head = one(the_app, "#page-title").region
        rpanel = one(the_app, "#rpanel").region
        search = one(the_app, "#resume-search").region
        hint = one(the_app, "#hint").region

        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 40): below 30 rows
        # there is no blank row under the title.
        gap = 1 if size[1] >= 30 else 0
        assert rpanel.y == head.bottom + gap, (size, head, rpanel)
        if gap:
            assert not lines[head.bottom].strip(), (size, lines[head.bottom])

        assert search.y == rpanel.y + 2, (size, rpanel, search)
        assert search.x == rpanel.x + 3, (size, rpanel, search)
        assert not lines[rpanel.y + 1][rpanel.x + 1 : rpanel.right - 1].strip(), (
            size,
            lines[rpanel.y : rpanel.y + 4],
        )

        assert rpanel.bottom == hint.y - 1, (size, rpanel, hint)
        assert not lines[rpanel.bottom - 2][rpanel.x + 1 : rpanel.right - 1].strip(), (
            size,
            lines[rpanel.bottom - 3 : rpanel.bottom],
        )
        assert not lines[hint.y - 1].strip(), (size, lines[hint.y - 1])


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (140, 40)])
async def test_resume_opened_task_has_one_line_spacing(
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LF3: an opened task leaves one blank row and two columns inside Past tasks."""
    _seed_history(tmp_path, monkeypatch)
    the_app = app()
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "resume")
        await pilot.press("enter")
        await settle(pilot, 10)
        lines = screen_lines(the_app)
        rpanel = one(the_app, "#rpanel").region
        card = one(the_app, "#resume-card").region
        hint = one(the_app, "#hint").region

        assert card.y == rpanel.y + 2, (size, rpanel, card)
        assert card.x == rpanel.x + 3, (size, rpanel, card)
        assert not lines[rpanel.y + 1][rpanel.x + 1 : rpanel.right - 1].strip(), (
            size,
            lines[rpanel.y : rpanel.y + 4],
        )
        date_row = lines[card.y][rpanel.x + 1 : rpanel.right - 1]
        assert date_row.startswith("  "), (size, date_row)
        assert "Local-8-27B" in date_row, (size, date_row)
        assert rpanel.bottom == hint.y - 1, (size, rpanel, hint)
        assert not lines[rpanel.bottom - 2][rpanel.x + 1 : rpanel.right - 1].strip(), (
            size,
            lines[rpanel.bottom - 3 : rpanel.bottom],
        )
