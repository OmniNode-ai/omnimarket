# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/metering lives inside /dashboard (OMN-26620 AC48).

Failure modes:
  M1  the / menu or the palette still lists /metering.
  M2  the Dashboard's Usage panel disagrees with `onex metering`, or drops tokens,
      cost or savings, in total or per model; an unmeasured cost reads as $0.00.
  M3  typing /metering opens a page of its own, or leaves the panel unfocused.
  M4  a hint, help line or message still names /metering as a page.
  M5  the panel is clipped or a row is cut at 80x24 or 160x48.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_metering import metering_command
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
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

_DESIGN = Path(cli_tui.__file__).with_name("tui_design.yaml")

REPORT = {
    "window": {"label": "all"},
    "runs_total": 300,
    "tokens_in": 9000,
    "tokens_out": 1200,
    "spend_usd": "0.50",
    "savings_usd": "3.00",
    "by_model": [
        {
            "model": "Local-8-27B",
            "runs": 200,
            "tokens_in": 6000,
            "tokens_out": 800,
            "spend_usd": "0.30",
            "savings_usd": "2.25",
        },
        {
            "model": "cohere/north-mini-code-preview-with-a-long-name:free",
            "runs": 100,
            "tokens_in": 3000,
            "tokens_out": 400,
            "spend_usd": None,
            "savings_usd": None,
        },
    ],
}


def _backend(answer: str, **kwargs: object) -> Backend:
    return Backend(by_command={**replies(), ("metering", "--json"): answer}, **kwargs)


def _flat(text: str) -> str:
    return " ".join(text.replace("│", " ").split())


async def test_menu_has_no_metering() -> None:
    """M1."""
    the_app = app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        listed = [" ".join(entry.path) for entry in the_app._matches("")]
        assert "dashboard" in listed
        assert "metering" not in listed
        assert the_app._matches("meter") == []
        titles = [c.title for c in the_app.get_system_commands(the_app.screen)]
        assert "/dashboard" in titles
        assert "/metering" not in titles


async def test_dashboard_usage_panel_matches_metering_reader(tmp_path: Path) -> None:
    """M2. The panel shows what the real `onex metering --json` answers."""
    from tests.test_omn19977_metering_renders_the_row import _install

    db, _ = _install(tmp_path)
    answered = await asyncio.to_thread(
        CliRunner().invoke, metering_command, ["--db", str(db), "--json"]
    )
    assert answered.exit_code == 0, answered.output
    row = json.loads(answered.stdout.strip().splitlines()[-1])
    figures = cli_tui.parse_metering(answered.stdout)
    assert figures is not None
    assert row["runs_total"] > 0
    assert row["by_model"]
    the_app = app(_backend(answered.stdout))
    async with the_app.run_test(size=(160, 48)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        shown = panels(the_app)
        # One table now, under the mockup's "By model" title (Dashboard review).
        assert shown["By model"].region.y >= shown["Last 7 days"].region.bottom
        said = _flat(text_in(the_app, shown["By model"]))
        assert (
            f"All time {row['runs_total']:,} {figures.tokens} "
            f"{figures.cost} {figures.saved}" in said
        )
        for model in row["by_model"]:
            assert model["model"] in said
        for name, runs, tokens, cost, saved in figures.models:
            assert f"{name} {runs:,} {tokens} {cost} {saved}" in said
        assert "Savings are modelled, not billed." in said


async def test_an_unmeasured_figure_never_reads_as_zero() -> None:
    """M2."""
    report = {**REPORT, "spend_usd": None, "savings_usd": None, "by_model": []}
    the_app = app(_backend(json.dumps(report)))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await pilot.press("end")
        await settle(pilot)
        said = _flat(text_in(the_app, panels(the_app)["By model"]))
        assert "Not measured Not measured" in said.split("All time", 1)[1], said
        assert "$0.00" not in said


@pytest.mark.parametrize(
    ("answer", "fail", "words"),
    [("{}", (), "first delegated task"), ("", (("metering",),), "Could not read")],
)
async def test_usage_panel_says_empty_or_unreadable(
    answer: str, fail: tuple[tuple[str, ...], ...], words: str
) -> None:
    """M2. One plain sentence, and `r` reads again."""
    backend = _backend(answer, fail=fail)
    # Amended 2026-12-06 (OMN-26620, screen review R1-15): with a readable
    # week By model shows the week, so the failed read is told with no week.
    the_app = app(backend, reading=lambda: usage().model_copy(update={"days": ()}))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "metering")
        said = _flat(text_in(the_app, panels(the_app)["By model"]))
        assert words in said
        assert "Traceback" not in said
        backend.fail = ()
        backend._by_command[("metering", "--json")] = json.dumps(REPORT)
        await pilot.press("r")
        await settle(pilot)
        assert "All time 300 " in _flat(text_in(the_app, panels(the_app)["By model"]))


@pytest.mark.parametrize("size", [(80, 24), (160, 48)])
async def test_typed_metering_opens_dashboard_usage(size: tuple[int, int]) -> None:
    """M3, M5."""
    the_app = app(_backend(json.dumps(REPORT)))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "metering")
        screen = the_app.screen
        assert type(screen).__name__ == "DashboardScreen"
        panel = screen.query_one("#by-model")
        assert screen.focused is panel
        board = screen.query_one("#board").region
        assert panel.region.y >= board.y
        assert panel.region.bottom <= board.bottom, "the whole panel is in view"
        assert panel.region.right <= size[0]
        said = text_in(the_app, panel)
        assert "…" not in said
        flat = _flat(said)
        assert "All time 300 " in flat
        assert "All time 300 10.2k" in flat
        assert "$0.30" in flat
        assert "$2.25" in flat
        assert "Not measured" in flat
        # A long model name folds: every part of it stays on screen.
        assert "long-name:free" in flat.replace(" ", "")
        await pilot.press("escape")
        await settle(pilot)
        assert type(the_app.screen).__name__ != "DashboardScreen"


async def test_dashboard_alone_does_not_focus_usage() -> None:
    """M3, the control."""
    the_app = app(_backend(json.dumps(REPORT)))
    async with the_app.run_test(size=(160, 48)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        assert the_app.screen.focused is not the_app.screen.query_one("#by-model")
        assert "Usage and cost" not in screen_text(the_app)


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def test_no_text_names_metering_page() -> None:
    """M4."""
    design = yaml.safe_load(_DESIGN.read_text(encoding="utf-8"))
    assert [s for s in _strings(design) if "/metering" in s] == []
    node = _DESIGN.parent
    for source in node.rglob("*.py"):
        assert "Run /metering" not in source.read_text(encoding="utf-8"), source.name
    helped = CliRunner().invoke(metering_command, ["--help"]).output
    assert "/dashboard" in " ".join(helped.split())
