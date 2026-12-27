# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Delegation and Dashboard pages hold no numbers and no task list (OMN-26620
AC205, AC206): tasks and savings are on the dashboard, in the browser.

Failure modes:
  N1  after finished tasks the Delegation page still shows a count, an amount, a past
      task or its answer.
  N2  the switch, its state, the model tried first or the way to the models goes
      together with the numbers, or is cut at 80x24.
  N3  nothing leads to the dashboard, or it opens with the mouse only, or with keys
      only.
  N4  the key line names a key that does nothing now.
  N5  the Dashboard page still shows the week, a chart, a model's use or an amount, or
      still reads them.
  N6  the state, start, stop, open or the cloud link goes together with them, or is cut
      at 80x24.
  N7  the top line of a page still counts today's tasks, also ones no model was asked.
  N8  /metering opens a page, shows other numbers than `onex metering`, shows $0.00
      for a figure that was not measured or is smaller than a cent, or shows the
      command's raw error.
  N9  a cost that covers only some of a model's tasks, or of all tasks, looks like
      the cost of all.
  N10 the cloud panel stands under the local one, or cuts its address, in a window
      with room for both, or stays where it was when the window changes.
  N11 "Open dash.omninode.ai" is plain text: a click on it opens nothing.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner
from textual.pilot import Pilot

from omnimarket import pricing
from omnimarket.cli.cli_metering import metering_command
from omnimarket.local_deployment.tenant_identity import mint_local_tenant_identity
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage
from omnimarket.nodes.node_onex_setup_effect.metering_page import parse_metering
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import ModelTuiUsage
from omnimarket.projection import sqlite_metering_summary
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.sqlite_metering_reader import default_metering_db_path
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    Backend,
    app,
    command,
    offline,
    one,
    replies,
    screen_text,
    settle,
    start,
    text_in,
    until,
)

__all__ = ["offline", "pytestmark"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

SIZES = [(80, 24), (130, 38)]
STOPPED = json.dumps({"status": "unavailable", "evidence": {}})
TASKS = (
    ("add a function and its check", None),
    ("compare two config layouts", None),
    ("explain a regular expression", "every_rung_failed"),
    ("draft a commit message", "returned_to_caller"),
    ("name the slowest of three loops", "refused_before_dispatch"),
)
REPORT = {
    "window": {"label": "all"},
    "runs_total": 300,
    "runs_measured": 200,
    "tokens_in": 9000,
    "tokens_out": 1200,
    "spend_usd": "0.0030",
    "savings_usd": "2.25",
    "by_model": [
        {
            "model": "a-model",
            "runs": 200,
            "runs_measured": 200,
            "tokens_in": 6000,
            "tokens_out": 800,
            "spend_usd": "0.0030",
            "savings_usd": "2.25",
        },
        {
            "model": "another-model-with-a-name-that-is-longer-than-most:free",
            "runs": 100,
            "runs_measured": 0,
            "tokens_in": 3000,
            "tokens_out": 400,
            "spend_usd": None,
            "savings_usd": None,
        },
    ],
}


@pytest.fixture
def finished(tmp_path: Path) -> Callable[[], ModelTuiUsage]:
    """Today's finished tasks in the store that the pages read, and that read: two
    answered, one failed, one given back and one that no model was asked."""
    db = default_metering_db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    tenant = str(mint_local_tenant_identity(db_path=db).tenant_uuid)
    store = SqliteDatabaseAdapter(db)
    priced = pricing.resolve_baseline_model(overlay={}, store={}).model
    now = datetime.now(UTC)
    for n, (title, cause) in enumerate(TASKS):
        store.upsert(
            "delegation_events",
            "correlation_id",
            {
                "correlation_id": f"t{n}",
                "tenant_id": tenant,
                "created_at": (now - timedelta(minutes=n)).isoformat(),
                "prompt_text": title,
                "response_text": "the answer",
                "delegated_to": priced,
                "model_name": priced,
                "task_type": "",
                "terminal_failure_cause": cause,
                "tokens_input": 100,
                "tokens_output": 10,
                "cost_usd": "0.5",
                "attempt_history": [],
            },
        )
    sqlite_metering_summary.refresh_metering_summary(db, tenant, priced, now)
    # The stand-in's models are not in the store, so their order is given here.
    known = {"order": (QWEN,)}
    return lambda: read_usage(tests_path=tmp_path / "none.json").model_copy(
        update=known
    )


def _flat(text: str) -> str:
    return " ".join(text.replace("│", " ").split())


def _page(the_app: OnexTui, body: str) -> str:
    return _flat(text_in(the_app, one(the_app, body)))


def _keys(the_app: OnexTui) -> str:
    return _flat(text_in(the_app, one(the_app, "#hint")))


async def _printed(the_app: OnexTui, pilot: Pilot[int], words: str) -> str:
    """What stands under the prompt once ``words`` are there."""

    def said() -> str:
        found = list(the_app.screen.query("#output"))
        return _flat(text_in(the_app, found[0])) if found else ""

    assert await until(pilot, lambda: words in said()), screen_text(the_app)
    return said()


def _metering(answer: str, fail: tuple[tuple[str, ...], ...] = ()) -> Backend:
    return Backend(by_command={**replies(), ("metering", "--json"): answer}, fail=fail)


@pytest.mark.parametrize("size", SIZES)
async def test_ac205_delegation_shows_the_switch_and_no_number(
    size: tuple[int, int], finished: Callable[[], ModelTuiUsage]
) -> None:
    """N1, N2."""
    the_app = app(reading=finished)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert await until(pilot, lambda: "Delegation is on" in screen_text(the_app))
        page = _page(the_app, "#deleg")
        assert f"Tasks try {QWEN} first." in page
        assert "Models ▸" in page
        assert "Your tasks and savings are on the dashboard." in page
        assert "Dashboard ▸" in page
        # The model's own name is the only thing on the page with a digit in it.
        assert not [c for c in page.replace(QWEN, "") if c.isdigit() or c == "$"], page
        for title, _ in TASKS:
            assert title not in screen_text(the_app)
        assert not any(w in page for w in ("Today", "Recent tasks", "saved", "spent"))
        board = the_app.screen.query_one("#deleg")
        assert board.max_scroll_y == 0, "the whole page is in view"


@pytest.mark.parametrize("how", ["down down enter", "right down enter", "click"])
async def test_ac205_the_dashboard_link_opens_the_dashboard(how: str) -> None:
    """N3."""
    the_app = app()
    async with the_app.run_test(size=(130, 38)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        if how == "click":
            await pilot.click("#deleg-dashboard")
        else:
            for key in how.split():
                await pilot.press(key)
        opened = await until(
            pilot, lambda: type(the_app.screen).__name__ == "DashboardScreen"
        )
        assert opened, screen_text(the_app)


async def test_ac205_the_key_line_names_only_keys_that_act() -> None:
    """N4: Enter on the switch turns it, and on a link it opens what the link says."""
    the_app = app()
    async with the_app.run_test(size=(130, 38)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert _keys(the_app) == "space turn off · esc back · ? keys"
        await pilot.press("down")
        await settle(pilot)
        assert _keys(the_app) == "enter open Models · esc back · ? keys"
        await pilot.press("down")
        await settle(pilot)
        assert _keys(the_app) == "enter open Dashboard · esc back · ? keys"
        await pilot.press("up", "up")
        await settle(pilot)
        assert _keys(the_app) == "space turn off · esc back · ? keys"


async def test_ac205_the_key_window_says_what_enter_does() -> None:
    """N4: no task is listed here any more, so Enter opens none."""
    the_app = app()
    async with the_app.run_test(size=(130, 38)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await pilot.press("question_mark")
        assert await until(pilot, lambda: bool(the_app.screen.query(".keys-group"))), (
            screen_text(the_app)
        )
        await settle(pilot)
        here = _flat(text_in(the_app, the_app.screen.query(".keys-group").first()))
    assert "enter flip the switch, or open a link" in here, here
    assert "open the task" not in here, here


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("running", [True, False], ids=["running", "stopped"])
async def test_ac206_the_dashboard_page_shows_its_state_and_the_ways_to_open(
    size: tuple[int, int], running: bool, finished: Callable[[], ModelTuiUsage]
) -> None:
    """N5, N6."""
    backend = Backend()
    if not running:
        backend._by_command[("dashboard", "status")] = STOPPED
    the_app = app(backend, reading=finished)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        word = "Running" if running else "Stopped"
        assert await until(pilot, lambda: word in _page(the_app, "#board"))
        await settle(pilot)
        page = _page(the_app, "#board")
        assert "Local dashboard" in page
        assert "Cloud" in page
        assert "In the browser." in page
        assert "Open " in page.split("In the browser.")[1], page
        if running:
            assert "http://127.0.0.1:8765" in page
            assert "enter open in browser" in page
            assert "s stop" in page
        else:
            assert "s start" in page
        gone = ("Last 7 days", "By model", "All time", "$", "Tokens", "Best day")
        assert not [w for w in gone if w in screen_text(the_app)], screen_text(the_app)
        # The local dashboard's own address is the only thing here with a digit in it.
        left = page.replace("http://127.0.0.1:8765", "")
        assert not [c for c in left if c.isdigit()], page
        assert the_app.screen.query_one("#board").max_scroll_y == 0, "all in view"
        assert not [c for c in backend.calls if c[:1] == ("metering",)], backend.calls


@pytest.mark.parametrize(("width", "beside"), [(80, False), (100, True), (140, True)])
async def test_ac206_the_cloud_panel_stands_beside_the_local_one(
    width: int, beside: bool
) -> None:
    """N10."""
    the_app = app()
    async with the_app.run_test(size=(width, 36)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await settle(pilot)
        local = one(the_app, "#local-panel").region
        cloud = one(the_app, "#cloud-panel").region
        page = _page(the_app, "#board")
        assert "http://127.0.0.1:8765" in page, page
        assert "Open dash.omninode.ai" in page, page
    if beside:
        assert cloud.x >= local.right
        assert (cloud.y, cloud.bottom) == (local.y, local.bottom)
    else:
        assert (cloud.x, cloud.y) == (local.x, local.bottom)


async def test_ac206_the_panels_follow_the_size_of_the_window() -> None:
    """N10."""
    the_app = app()
    async with the_app.run_test(size=(130, 36)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")

        def below() -> bool:
            local = one(the_app, "#local-panel").region
            cloud = one(the_app, "#cloud-panel").region
            return (cloud.x, cloud.y) == (local.x, local.bottom)

        await settle(pilot)
        assert not below()
        await pilot.resize_terminal(80, 36)
        assert await until(pilot, below), screen_text(the_app)
        await pilot.resize_terminal(130, 36)
        assert await until(pilot, lambda: not below()), screen_text(the_app)


async def test_ac206_the_cloud_dashboard_is_a_link() -> None:
    """N11: every letter of it, or a click on some of them opens nothing."""
    the_app = app()
    async with the_app.run_test(size=(100, 36)) as pilot:
        await start(pilot)
        await command(pilot, "dashboard")
        await settle(pilot)
        linked = {
            segment.style.link: segment.text
            for strip in the_app.screen._compositor.render_strips()
            for segment in strip
            if segment.style and segment.style.link
        }
    assert linked == {"https://dash.omninode.ai": "Open dash.omninode.ai"}


@pytest.mark.parametrize("page", ["config", "model", "delegation", "dashboard"])
async def test_ac188_ac206_the_top_line_counts_no_tasks(
    page: str, finished: Callable[[], ModelTuiUsage]
) -> None:
    """N7."""
    the_app = app(reading=finished)
    async with the_app.run_test(size=(130, 38)) as pilot:
        await start(pilot)
        await command(pilot, page)
        await settle(pilot, 12)
        line = _flat(text_in(the_app, one(the_app, "#page-title")))
        assert "delegation on" in line
        assert "today" not in line, line
        assert "failed" not in line, line


async def test_ac206_metering_prints_the_numbers_of_onex_metering(
    tmp_path: Path,
) -> None:
    """N8: what the real command answers, one row a model and one for all of them."""
    from tests.test_omn19977_metering_renders_the_row import _install

    db, _ = _install(tmp_path)
    answered = await asyncio.to_thread(
        CliRunner().invoke, metering_command, ["--db", str(db), "--json"]
    )
    assert answered.exit_code == 0, answered.output
    figures = parse_metering(answered.stdout)
    assert figures is not None
    assert figures.tasks > 0
    assert figures.models
    # The amounts as the command itself prints them, without --json.
    read = await asyncio.to_thread(
        CliRunner().invoke, metering_command, ["--db", str(db)]
    )
    lines = dict(re.findall(r"^(Spent|Saved) +(\S+)$", read.output, re.MULTILINE))
    assert set(lines) == {"Spent", "Saved"}, read.output
    the_app = app(_metering(answered.stdout))
    async with the_app.run_test(size=(130, 38)) as pilot:
        await start(pilot)
        await command(pilot, "metering")
        said = await _printed(the_app, pilot, "All time")
        assert len(the_app.screen_stack) == 1, "no page opens"
        for name, runs, tokens, cost, saved in figures.models:
            assert f"{name} {runs:,} {tokens} {cost} {saved}" in said
        assert (
            f"All time {figures.tasks:,} {figures.tokens} "
            f"{figures.cost} {figures.saved}" in said
        )
        total = said.split("All time", 1)[1].replace("*", "").split()
        amounts = [lines[name] for name in ("Spent", "Saved")]
        assert total[2:4] == amounts, (said, read.output)
        assert "Savings are modelled, not billed." in said


@pytest.mark.parametrize("size", SIZES)
async def test_ac206_an_unmeasured_figure_is_not_printed_as_zero(
    size: tuple[int, int],
) -> None:
    """N8: and a long model name is folded, not cut."""
    the_app = app(_metering(json.dumps(REPORT)))
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "metering")
        said = await _printed(the_app, pilot, "All time")
        assert "a-model 200 6.8k $0.0030 $2.2500" in said
        assert "100 3.4k Not measured Not measured" in said
        assert "$0.0000" not in said
        assert "than-most:free" in said.replace(" ", "")
        assert "…" not in said


@pytest.mark.parametrize(
    ("measured", "row", "total"),
    [
        (150, "$0.0030* $2.2500*", "$0.0030* $2.2500*"),
        (200, "$0.0030 $2.2500", "$0.0030* $2.2500*"),
        (300, "$0.0030 $2.2500", "$0.0030 $2.2500"),
    ],
    ids=["a model in part", "another model not", "everything"],
)
async def test_ac206_a_figure_of_only_some_tasks_is_marked(
    measured: int, row: str, total: str
) -> None:
    """N9: and the line below says what the mark means."""
    model = {**REPORT["by_model"][0], "runs_measured": min(measured, 200)}
    report = {**REPORT, "by_model": [model], "runs_measured": measured}
    the_app = app(_metering(json.dumps(report)))
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "metering")
        said = await _printed(the_app, pilot, "All time")
        assert f"a-model 200 6.8k {row} All time" in said
        assert re.search(rf"All time 300 10.2k {re.escape(total)} ", said), said
        words = "* counts only the tasks whose cost was measured."
        assert (words in said) is ("*" in total), said


async def test_ac206_a_loss_is_printed_with_its_sign_before_the_dollar() -> None:
    """N8: as the line under a finished task prints it."""
    model = {**REPORT["by_model"][0], "savings_usd": "-0.5"}
    report = {**REPORT, "by_model": [model], "savings_usd": "-0.5"}
    the_app = app(_metering(json.dumps(report)))
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "metering")
        said = await _printed(the_app, pilot, "All time")
        assert "a-model 200 6.8k $0.0030 -$0.5000" in said
        assert "$-" not in said


@pytest.mark.parametrize(
    ("answer", "fail", "words"),
    [
        ("{}", (), "No usage yet."),
        ("", (("metering",),), "Could not read your usage."),
    ],
    ids=["nothing yet", "not readable"],
)
async def test_ac206_metering_says_plainly_when_it_has_no_numbers(
    answer: str, fail: tuple[tuple[str, ...], ...], words: str
) -> None:
    """N8."""
    the_app = app(_metering(answer, fail=fail))
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "metering")
        said = await _printed(the_app, pilot, words)
        assert "the provider refused it" not in said
        assert len(the_app.screen_stack) == 1, "no page opens"
