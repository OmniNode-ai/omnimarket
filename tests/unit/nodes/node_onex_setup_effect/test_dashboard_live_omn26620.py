# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Dashboard and Delegation pages while a task lands (OMN-26620).

Found by the operator on the Dashboard tab. Failure modes:
  W1  an open page never shows a task that landed after it opened.
  W2  an open page reads the usage again although the history did not change.
  W3  the watch outlives its page.
  T1  two tables list the same models, in different words.
  T2  a partly measured model takes a second row.
  G1  the Last 7 days panel keeps an empty gap under its totals.
  C1  the unmeasured line offers a refresh that measures nothing, and no reason.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_history, cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiUsage,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    Backend,
    app,
    command,
    offline,
    panels,
    replies,
    screen_text,
    settle,
    start,
    text_in,
    usage,
)

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_REPORT = {
    "runs_total": 300,
    "tokens_in": 9000,
    "tokens_out": 1200,
    "spend_usd": "0.00",
    "savings_usd": "3.00",
    "by_model": [
        {
            "model": QWEN,
            "runs": 200,
            "runs_measured": 200,
            "tokens_in": 6000,
            "tokens_out": 800,
            "spend_usd": "0.00",
            "savings_usd": "2.25",
        },
        {
            "model": "Qwen4-35B-A3B",
            "runs": 100,
            "runs_measured": 40,
            "tokens_in": 3000,
            "tokens_out": 400,
            "spend_usd": "0.00",
            "savings_usd": "0.75",
        },
    ],
}


def _flat(text: str) -> str:
    return " ".join(text.replace("│", " ").split())


def _backend(report: dict[str, object] = _REPORT) -> Backend:
    return Backend(by_command={**replies(), ("metering", "--json"): json.dumps(report)})


class _Store:
    """The history file and what a read of it answers."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.path = tmp_path / "delegation.sqlite"
        self.path.write_bytes(b"one")
        monkeypatch.setattr(cli_history, "default_metering_db_path", lambda: self.path)
        monkeypatch.setattr(cli_tui, "_HISTORY_POLL_S", 0.05, raising=False)
        self.title = "the first task"
        self.reads = 0

    def reading(self) -> ModelTuiUsage:
        self.reads += 1
        return usage(task_title=self.title)

    def land(self, title: str, suffix: str = "") -> None:
        self.title = title
        target = self.path.with_name(self.path.name + suffix)
        with target.open("ab") as handle:
            handle.write(b"more")


async def _waited(pilot: object, seconds: float = 0.4) -> None:
    await asyncio.sleep(seconds)
    await settle(pilot)  # type: ignore[arg-type]


def test_the_history_is_watched_every_two_seconds() -> None:
    assert cli_tui._HISTORY_POLL_S == 2.0


@pytest.mark.parametrize("suffix", ["", "-wal"])
async def test_delegation_redraws_when_a_task_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    """W1, W2."""
    store = _Store(tmp_path, monkeypatch)
    the_app = app(reading=store.reading)
    async with the_app.run_test(size=(160, 48)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await _waited(pilot)
        assert "the first task" in screen_text(the_app)
        reads = store.reads
        await _waited(pilot)
        assert store.reads == reads, "an unchanged history is not read again"
        store.land("a task that just landed", suffix)
        await _waited(pilot)
        assert "a task that just landed" in screen_text(the_app)


async def test_dashboard_redraws_when_a_task_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W1: both the week and the by-model figures."""
    store = _Store(tmp_path, monkeypatch)
    backend = _backend()
    the_app = app(backend, reading=store.reading)
    async with the_app.run_test(size=(160, 48)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await _waited(pilot)
        assert "All time 300 " in _flat(screen_text(the_app))
        backend._by_command[("metering", "--json")] = json.dumps(
            {**_REPORT, "runs_total": 301}
        )
        reads = store.reads
        await _waited(pilot)
        assert "All time 301 " not in _flat(screen_text(the_app))
        store.land("another")
        await _waited(pilot)
        assert store.reads > reads
        assert "All time 301 " in _flat(screen_text(the_app))


async def test_the_watch_stops_when_the_page_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W3."""
    store = _Store(tmp_path, monkeypatch)
    the_app = app(reading=store.reading)
    async with the_app.run_test(size=(160, 48)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await pilot.press("escape")
        await _waited(pilot)
        reads = store.reads
        store.land("after the page closed")
        await _waited(pilot)
        assert store.reads == reads


@pytest.mark.parametrize("size", [(80, 24), (160, 48)])
async def test_one_table_lists_each_model_once(size: tuple[int, int]) -> None:
    """T1, T2."""
    the_app = app(_backend())
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        assert "Usage" not in panels(the_app)
        the_app.screen.query_one("#by-model").scroll_visible(animate=False)
        await settle(pilot)
        panel = panels(the_app)["By model"]
        said = text_in(the_app, panel)
        assert said.count("Qwen4-35B-A3B") == 1
        assert said.count(QWEN) == 1
        flat = _flat(said)
        for head in ("Tasks", "Tokens", "Spent", "Saved"):
            assert head in flat
        assert f"{QWEN} 200 6.8k $0.00 $2.25" in flat
        assert "Qwen4-35B-A3B 100 3.4k $0.00* $0.75*" in flat
        assert "measured" not in flat.split("* ")[0]
        assert "* counts only the tasks whose cost was measured." in flat
        table = the_app.screen.query_one("#usage-models").region
        assert table.height == 4, "a heading, one row a model, and All time"


async def test_a_fully_measured_table_has_no_mark() -> None:
    """T2, the control."""
    report = {**_REPORT, "by_model": _REPORT["by_model"][:1]}  # type: ignore[index]
    the_app = app(_backend(report))
    async with the_app.run_test(size=(160, 48)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        assert "*" not in text_in(the_app, panels(the_app)["By model"])


def _part_measured(**counts: int) -> ModelTuiUsage:
    shown = usage()
    last = shown.days[-1].model_copy(
        update={"spent_usd": None, "saved_usd": None, **counts}
    )
    return shown.model_copy(update={"days": (*shown.days[:-1], last)})


@pytest.mark.parametrize("size", [(80, 24), (160, 48)])
async def test_the_week_panel_has_no_empty_gap(size: tuple[int, int]) -> None:
    """G1."""
    the_app = app(_backend(), reading=lambda: _part_measured(unknown_spend=2))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        screen = the_app.screen
        # 2026-12-05: from 40 rows the figures are tiles; the line sits under them.
        tiles = screen.query_one("#week-tiles")
        figures = (tiles if tiles.display else screen.query_one("#week-figures")).region
        problem = screen.query_one("#usage-problem").region
        # 2026-12-05: the chart draws tasks beside them; the line sits right under.
        assert screen.query_one("#week-chart").display
        assert problem.y - figures.bottom <= 1


@pytest.mark.parametrize(
    ("counts", "words"),
    [
        ({"unknown_spend": 2}, "2 tasks ran on a model with no known price"),
        ({"unknown_spend": 1}, "1 task ran on a model with no known price"),
        ({"unknown_tokens": 3}, "3 tasks reported no token count"),
        ({"untotalled": 4}, "4 tasks are not totalled yet"),
        ({}, "Some costs are not measured."),
    ],
)
async def test_an_unmeasured_cost_says_why(counts: dict[str, int], words: str) -> None:
    """C1."""
    the_app = app(_backend(), reading=lambda: _part_measured(**counts))
    async with the_app.run_test(size=(160, 48)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        said = _flat(text_in(the_app, panels(the_app)["Last 7 days"]))
        assert words in said
        assert "Press r" not in said


def test_the_day_reader_keeps_why_a_cost_is_unmeasured() -> None:
    """C1: the reasons come from the stored day row."""
    from omnimarket.nodes.node_onex_setup_effect import cli_usage

    day = cli_usage._stored_day(
        usage().days[0].day,
        {"runs_total": 5, "runs_unknown_spend": 2, "runs_unknown_tokens": 1},
    )
    assert (day.unknown_spend, day.unknown_tokens, day.untotalled) == (2, 1, 0)
    assert day.spent_usd is None
    assert day.saved_usd is None
