# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 operator screenshots 2026-12-06 (Delegation tab): W4, W6, W7.

Failure modes:
  W4a  a toast, drawn top right, covers the header's status line or the first
       line of a panel (the header rows change when a toast is up).
  W4b  a toast moved down lands on the hint line, or the prompt box on the
       welcome, instead of above it.
  W4c  a long message makes a toast of many lines that climbs back up over the
       header.
  W6a  the Recent tasks detail pane's first line (the task text) is one line
       high and cut at the right edge with no ellipsis, while the lines under
       it wrap.
  W6b  the fix wraps the text but drops its tail or the time and model.
  W7a  an icon the font draws wide leaves no gap before the name ("▦Dashboard").
  W7b  the fix pads some tabs and not others: the names start at different
       offsets inside their boxes.
  W7c  the extra cell makes the row spill past 80 columns or hides a name.
"""

from __future__ import annotations

import re

import pytest
from rich.cells import cell_len
from textual.pilot import Pilot
from textual.widgets._toast import Toast

from omnimarket.nodes.node_onex_setup_effect import cli_shell
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DelegationScreen,
    ModelTuiSelection,
    OnexTui,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    screen_lines,
    settle,
    start,
    usage,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SIZES = [(120, 40), (80, 24)]
LONG_TASK = (
    "list every visual or textual difference between the two config layouts "
    "and explain which one the dashboard should use for the beta"
)
LONG_ERROR = "The provider refused the request and gave no reason. " * 6


def _toasts(the_app: OnexTui) -> list[Toast]:
    return list(the_app.screen.query(Toast))


async def _raise_three(the_app: OnexTui, pilot: Pilot[int]) -> None:
    the_app.toast(
        "Delegation is on: the onex plugin is enabled in Claude Code.",
        "success",
        title="Done",
    )
    the_app.toast(LONG_ERROR, "error", title="Failed")
    the_app.toast("Key saved for OpenRouter", "info")
    await settle(pilot, 12)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("where", ["delegation", "welcome"])
async def test_w4_toasts_never_cover_the_header_or_the_foot(
    size: tuple[int, int], where: str
) -> None:
    """W4a, W4b, W4c: header rows read the same with toasts up, and every toast
    sits between the header and the hint line (or the prompt box)."""
    the_app = app()
    async with the_app.run_test(size=size, notifications=True) as pilot:
        await start(pilot)
        if where == "delegation":
            await command(pilot, "delegation")
            head = one(the_app, "#page-title").region.bottom
            foot = one(the_app, "#hint").region.y
        else:
            head = one(the_app, "#header").region.bottom
            foot = one(the_app, "#promptrow").region.y
        before = screen_lines(the_app)[:head]
        await _raise_three(the_app, pilot)
        shown = _toasts(the_app)
        assert shown, "no toast was drawn"
        for toast in shown:
            assert toast.region.y >= head, (head, toast.region)
            assert toast.region.bottom <= foot, (foot, toast.region)
            # Title, two lines and the frame: never a tall toast (W4c).
            assert toast.region.height <= 5, toast.region
            assert toast.region.right >= size[0] - 4, toast.region
        assert screen_lines(the_app)[:head] == before


@pytest.mark.parametrize("size", SIZES)
async def test_w6_recent_task_detail_first_line_wraps(size: tuple[int, int]) -> None:
    """W6a, W6b: the task text under the Recent tasks table wraps like the lines
    under it, tail and time included."""
    the_app = app(reading=lambda: usage(task_title=LONG_TASK))
    async with the_app.run_test(size=size, notifications=True) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        screen = the_app.screen
        if not screen.has_class("-answered"):
            # A short window keeps the list alone; the pane's own rule is what
            # is tested, so show it.
            screen.add_class("-answered")
            await settle(pilot, 8)
            assert isinstance(screen, DelegationScreen), screen
            screen._show_answer(0)
            await settle(pilot, 8)
        head = one(the_app, "#deleg-answer-head")
        # The head wraps: its height follows its text, not one fixed line.
        assert head.styles.height is not None
        assert head.styles.height.is_auto
        wrapped = head.get_content_height(the_app.size, the_app.size, head.size.width)
        assert wrapped >= 2, (wrapped, head.size)
        lines = screen_lines(the_app)
        if head.region.bottom > len(lines):
            # 80x24 puts the pane below the fold: the widget's own height is
            # what the window would show.
            return
        assert head.region.height >= 2, head.region
        words = " ".join(
            lines[y][head.region.x : head.region.right].strip()
            for y in range(head.region.y, head.region.bottom)
        )
        assert LONG_TASK in re.sub(r"\s+", " ", words), words


_NAMES = ("Providers", "Models", "Delegation", "Dashboard", "Docker")


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("mode", ["plain", "nerd", "ascii"])
async def test_w7_every_tab_reads_icon_space_name_alike(
    size: tuple[int, int], mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W7a, W7b, W7c: in each box the icon sits in a two-cell field, one space
    follows and then the name, so a glyph drawn wide still leaves one space."""
    design = cli_shell.tui_design()
    switched = design.model_copy(
        update={"icons": design.icons.model_copy(update={"mode": mode})}
    )
    monkeypatch.setattr(cli_shell, "tui_design", lambda: switched)
    the_app = app()
    async with the_app.run_test(size=size, notifications=True) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        row = screen_lines(the_app)[1]
        fields = {}
        for name in _NAMES:
            assert name in row, (name, row)
            at = row.index(name)
            left = row.rindex("│", 0, at)
            inner = row[left + 1 : at].lstrip()
            assert inner.endswith(" "), (name, row)
            assert inner.strip(), (name, "no icon", row)
            fields[name] = cell_len(inner)
        assert set(fields.values()) == {3}, fields
        assert cell_len(row.rstrip()) <= size[0], row


@pytest.mark.parametrize("size", SIZES)
async def test_r1_18_a_failed_model_count_comes_before_the_providers(
    size: tuple[int, int],
) -> None:
    """R1-18: "2 providers - 2 models not working" read as if providers failed.
    Failure modes: the problem count stays after the providers; the fix drops the
    providers count altogether."""
    from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
        AION2,
        AION3,
        QWEN,
        selection,
    )

    def chosen() -> ModelTuiSelection:
        base = selection()
        entries = tuple(
            e.model_copy(update={"status": "failed"})
            if e.model_id in (AION2, AION3)
            else e
            for e in base.entries
        )
        return (
            base.model_copy(update={"entries": entries})
            if hasattr(base, "model_copy")
            else base
        )

    the_app = app(chosen=chosen)
    async with the_app.run_test(size=size, notifications=True) as pilot:
        await start(pilot)
        await command(pilot, "model")
        head = " ".join(" ".join(screen_lines(the_app)[:7]).split())
        assert "2 models not working \u00b7 2 providers" in head, head
        assert QWEN  # the sample is the one the other tests use
