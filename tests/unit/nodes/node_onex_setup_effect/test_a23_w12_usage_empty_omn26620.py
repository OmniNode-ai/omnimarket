# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 33 (AC145): no usage yet is not drawn as an error.

Failure modes:
  W33a  the Dashboard week panel says "Your usage couldn't be read" (with a dot
        and a fix) for an install that simply has no tasks yet.
  W33b  the Delegation Today panel says "Not measured" for the same install.
  W33c  a read that really failed loses its error sentence (over-correction).
  W33d  the reader cannot tell "nothing recorded" from "the store is broken".
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiUsage,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    no_usage,
    offline,
    panels,
    screen_text,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    all_in,
    lines_of,
    span_of,
    text_of,
    token,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

EMPTY = "No tasks yet. Your first delegated task shows here."


def _flat(text: str) -> str:
    return " ".join(text.replace("│", " ").split())


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_the_dashboard_week_is_calm_with_no_tasks(size: tuple[int, int]) -> None:
    """W33a."""
    the_app = app(reading=no_usage)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        week = _flat(text_in(the_app, panels(the_app)["Last 7 days"]))
        assert EMPTY in week, week
        assert "couldn't be read" not in week, week
        assert "●" not in week, week
        note = the_app.screen.query_one("#usage-problem")
        row = next(r for r in lines_of(the_app, note) if "No tasks yet" in text_of(r))
        assert all_in(span_of(row, "No tasks yet"), token(the_app.theme, "muted"))


async def test_the_delegation_today_panel_is_calm_with_no_tasks() -> None:
    """W33b."""
    the_app = app(reading=no_usage)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await settle(pilot)
        today = _flat(text_in(the_app, the_app.screen.query_one("#today-panel")))
        assert EMPTY in today, today
        assert "Not measured" not in today, today


def _broken() -> object:
    raise OSError("usage store unavailable")


def _half_read() -> ModelTuiUsage:
    """The reader ran, but a store it needs was broken (W33d sets this)."""
    return ModelTuiUsage(unreadable=True)


_FAILED = pytest.mark.parametrize("reading", [_broken, _half_read])


@_FAILED
async def test_a_failed_read_still_says_so_on_the_dashboard(reading) -> None:
    """W33c."""
    the_app = app(reading=reading)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        said = _flat(screen_text(the_app))
        assert "Your usage couldn't be read" in said, said
        assert EMPTY not in said, said


@_FAILED
async def test_a_failed_read_still_says_so_on_delegation(reading) -> None:
    """W33c."""
    the_app = app(reading=reading)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await settle(pilot)
        today = _flat(text_in(the_app, the_app.screen.query_one("#today-panel")))
        assert "Not measured" in today, today
        assert EMPTY not in today, today


def test_the_reader_tells_nothing_recorded_from_a_broken_store(tmp_path: Path) -> None:
    """W33d."""
    missing = read_usage(db_path=tmp_path / "none.sqlite")
    assert missing.unreadable is False
    broken = tmp_path / "broken.sqlite"
    broken.write_bytes(b"this is not a database" * 100)
    assert read_usage(db_path=broken).unreadable is True
    # A real, empty store that has no identity yet is nothing recorded.
    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(empty).close()
    assert read_usage(db_path=empty).unreadable is False
