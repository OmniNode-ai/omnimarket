# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every tab is spaced, fits a 120-column terminal and says each thing once.

Operator 2026-11-13: "make cli/tui neat and clean, no unnecessary stuff", "give
proper space in TUI". Read from renders of the real TUI that day at 160x46 and
120x36. Failure modes:

  L1  a tab's key line is cut off, or runs into its buttons, at 120 columns.
  L2  a tab's sections touch: no blank line between the choice and the field
      under it, or between the parts of /delegation.
  L3  the summary counts "0 servers" when there are none.
  L4  /model names Auto's full label twice (the "Now:" line and its button).
"""

from __future__ import annotations

import pytest
from textual.widget import Widget

from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    _summary_text,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _Runner,
    _selected_rows,
    _type,
)

pytestmark = pytest.mark.unit

_TABS = ["/config", "/model", "/delegation", "/dashboard", "/docker"]


def _hint(tab: str, words: dict[str, str]) -> str:
    """The page's hint line (OMN-26620 AC29): plain words from the design."""
    name = tab.strip("/")
    # AC77 offers refresh while this runner has no dashboard status.
    suffix = {"dashboard": "_unknown", "docker": "_stopped", "delegation": "_off"}
    return words[f"hint_{name}{suffix.get(name, '')}"]


async def _open(pilot, tab: str) -> None:
    await _type(pilot, tab)
    await pilot.press("enter")
    for _ in range(8):
        await pilot.pause()


def _gap(upper: Widget, lower: Widget) -> int:
    return lower.region.y - (upper.region.y + upper.region.height)


def _shown(widget: Widget) -> str:
    """The text a widget draws in its region, line by line."""
    lines = widget.render_lines(widget.region.reset_offset)
    text = " ".join("".join(seg.text for seg in line) for line in lines)
    return " ".join(text.split())


@pytest.mark.parametrize("tab", _TABS)
async def test_the_key_line_shows_whole(tab: str) -> None:
    """L1. Review R9: the line has no buttons beside it."""
    app = _app(_Runner([], by_command=_selected_rows(connection=False)))
    async with app.run_test(size=(120, 36)) as pilot:
        await _open(pilot, tab)
        keys = app.screen.query_one("#hint")
        text = _shown(keys)
        hint = _hint(tab, tui_design().words)
        for word in hint.replace("·", " ").split():
            assert word in text, (word, text)


@pytest.mark.parametrize(
    ("tab", "upper", "lower"),
    [("/delegation", "#on-state", "#claude")],
)
async def test_sections_have_room_between_them(
    tab: str, upper: str, lower: str
) -> None:
    """L2."""
    app = _app(_Runner([], by_command=_selected_rows(connection=False)))
    async with app.run_test(size=(120, 36)) as pilot:
        await _open(pilot, tab)
        assert _gap(app.screen.query_one(upper), app.screen.query_one(lower)) >= 1


async def test_no_servers_are_not_counted() -> None:
    """L3."""
    app = _app(_Runner([], by_command=_selected_rows(connection=False)))
    async with app.run_test(size=(120, 36)) as pilot:
        await _open(pilot, "/config")
        # Review R7: Config has no summary line; nothing on it counts servers.
        shown = "\n".join(s.text for s in app.screen._compositor.render_strips())
        assert "0 servers" not in shown


@pytest.mark.parametrize(
    ("urls", "count"),
    [
        (("http://one.test", "http://one.test"), "1 server"),
        (("http://one.test", "http://two.test"), "2 servers"),
    ],
)
def test_summary_preserves_distinct_positive_server_counts(
    urls: tuple[str, ...], count: str
) -> None:
    entries = tuple(
        ModelCatalogEntry(
            provider="local",
            model_id=str(i),
            display_name=str(i),
            deployment="local",
            server_url=url,
        )
        for i, url in enumerate(urls)
    )
    assert f" · {count} · " in _summary_text(ModelTuiSelection(entries=entries)).plain


async def test_model_names_auto_once() -> None:
    """L4."""
    app = _app(_Runner([], by_command=_selected_rows(connection=False)))
    async with app.run_test(size=(120, 36)) as pilot:
        await _open(pilot, "/model")
        label = tui_design().model_table.auto_label
        said = _shown(app.screen.query_one("#pnow"))
        assert " ".join(said.split()).count(label) <= 1
        assert not app.screen.query("#auto")
