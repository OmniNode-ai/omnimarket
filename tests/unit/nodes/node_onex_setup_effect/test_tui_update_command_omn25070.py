# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/update in the onex TUI (OMN-25070 AC33, spec amendment 6, 2026-12-08).

Driven headless through the real command tree, with the update handler replaced
by a stand-in so nothing is installed and no index is read.

Failure modes each test catches: /update missing from the / list or out of the
approved order; /update running other code than onex update; updating without
asking, or changing anything after "Not now"; an up-to-date onex or an index
that cannot be read shown as an update; the restart choice missing, or Restart
now not reopening onex; /update while a task runs; the daily notice shown more
than once a day, shown when nothing is newer, slowing or breaking the start when
offline, or checked when the caller did not ask for it.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from omnibase_core.cli.cli_commands import cli
from omnibase_core.errors.model_onex_error import ModelOnexError
from textual.pilot import Pilot

if TYPE_CHECKING:
    from textual.worker import Worker

from omnimarket.models.onex_update import EnumOnexUpdateStatus, ModelOnexUpdateRequest
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    ModelOnexUpdatePlan,
    ModelOnexUpdateResult,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _log_text,
    _Runner,
    _status,
    _type,
)

pytestmark = pytest.mark.unit

OLD, NEW = "0.0.3", "0.0.4"
NOTICE = f"onex {NEW} is available. Type /update to update."


class _Updater:
    """Stands in for HandlerOnexUpdate: records each plan and install."""

    def __init__(self) -> None:
        self.status = EnumOnexUpdateStatus.UPDATE
        self.plan_error: str | None = None
        self.plans: list[ModelOnexUpdateRequest] = []
        self.applied = 0

    def plan(self, request: ModelOnexUpdateRequest) -> ModelOnexUpdatePlan:
        self.plans.append(request)
        if self.plan_error is not None:
            raise ModelOnexError(self.plan_error)
        installed = NEW if self.status is EnumOnexUpdateStatus.CURRENT else OLD
        return ModelOnexUpdatePlan(status=self.status, installed=installed, target=NEW)

    def apply(
        self,
        request: ModelOnexUpdateRequest,
        plan: ModelOnexUpdatePlan,
        progress: Callable[[int], None] | None = None,
    ) -> ModelOnexUpdateResult:
        # The real handler's signature: the bar is told how far it has got.
        self.applied += 1
        if progress is not None:
            for percent in (0, 40, 100):
                progress(percent)
        return ModelOnexUpdateResult(plan=plan, applied=True)

    def repair_delegation(self) -> dict[str, object] | None:
        return None


@pytest.fixture
def updater(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Updater:
    fake = _Updater()
    monkeypatch.setattr(cli_tui, "_updater", lambda: fake)
    monkeypatch.setenv("HOME", str(tmp_path))
    return fake


def _app(*, check_updates: bool = False) -> OnexTui:
    return OnexTui(
        root=cli, runner=_Runner([]), load_status=_status, check_updates=check_updates
    )


async def _settle(
    pilot: Pilot[object], until: Callable[[], bool], seconds: float = 5.0
) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not until():
        await pilot.pause(0.05)


def test_tui_update_command_is_the_fifteenth_command() -> None:
    names = [path[0] for path in tui_design().customer_commands]
    assert len(names) == 15, names
    assert names[names.index("theme") + 1] == "update", names
    shortcut = tui_design().shortcut_for(["update"])
    assert shortcut is not None
    assert shortcut.action == "update"
    assert shortcut.help == "Update onex; settings and login stay."


async def test_tui_update_command_is_listed(updater: _Updater) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await pilot.press("slash")
        listed = [
            next(w for w in str(o.prompt).split() if w.startswith("/"))
            for o in app.query_one("#palette").options
        ]
        assert listed[listed.index("/theme") + 1] == "/update", listed


async def test_tui_update_command_asks_updates_and_offers_restart(
    updater: _Updater,
) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await _type(pilot, "/update")
        await pilot.press("enter")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
        assert isinstance(app.screen, cli_tui.UpdateScreen)
        assert f"Installed version: onex {OLD}." in _log_text(app)
        assert updater.applied == 0  # nothing before the person says so
        await pilot.click("#update-yes")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.RestartScreen))
        assert updater.applied == 1
        text = _log_text(app)
        # The approved mock-up's lines: the answer stays on screen, one bar.
        assert f"Update to onex {NEW}? [Y/n] y" in text
        assert f"Updating onex to version: {NEW}" in text
        assert "100%" in text
        assert f"Updated to onex {NEW}. Your settings and login stay." in text
        assert isinstance(app.screen, cli_tui.RestartScreen)
        await pilot.click("#restart-later")
        await pilot.pause()
        assert "Restart onex to use it." in _log_text(app)
        assert app.return_value is None


async def test_tui_update_command_restart_now_exits_to_reopen(
    updater: _Updater,
) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await _type(pilot, "/update")
        await pilot.press("enter")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
        await pilot.click("#update-yes")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.RestartScreen))
        await pilot.click("#restart-now")
        # The update worker resumes after the dismissal and only then exits; one
        # pause is not enough on a loaded runner, so wait for the exit itself.
        await _settle(pilot, lambda: app.return_value is not None)
    assert app.return_value == cli_tui.RESTART


def test_tui_update_command_restart_reopens_onex(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[str, list[str]]] = []
    onex = str(tmp_path / "bin" / "onex")
    monkeypatch.setattr(OnexTui, "run", lambda _self: cli_tui.RESTART)
    monkeypatch.setattr(os, "execv", lambda path, argv: calls.append((path, argv)))
    monkeypatch.setattr(sys, "argv", [onex, "tui"])
    assert cli_tui.tui_command.callback is not None
    cli_tui.tui_command.callback()
    assert calls == [(onex, [onex])]


async def test_tui_update_command_not_now_changes_nothing(updater: _Updater) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await _type(pilot, "/update")
        await pilot.press("enter")
        await _settle(pilot, lambda: isinstance(app.screen, cli_tui.UpdateScreen))
        await pilot.click("#update-no")
        await pilot.pause()
        assert updater.applied == 0
        assert "Nothing was changed." in _log_text(app)


async def test_tui_update_command_already_current(updater: _Updater) -> None:
    updater.status = EnumOnexUpdateStatus.CURRENT
    app = _app()
    async with app.run_test() as pilot:
        await _type(pilot, "/update")
        await pilot.press("enter")
        await _settle(
            pilot, lambda: f"Version {NEW} already installed" in _log_text(app)
        )
        assert f"Version {NEW} already installed" in _log_text(app)
        assert not isinstance(app.screen, cli_tui.UpdateScreen)
        assert updater.applied == 0


async def test_tui_update_command_says_why_it_cannot(updater: _Updater) -> None:
    updater.plan_error = "Could not read the latest onex version. Nothing was changed."
    app = _app()
    async with app.run_test() as pilot:
        await _type(pilot, "/update")
        await pilot.press("enter")
        await _settle(pilot, lambda: "Could not read" in _log_text(app))
        assert updater.plan_error in _log_text(app)
        assert not isinstance(app.screen, cli_tui.UpdateScreen)
        assert updater.applied == 0


async def test_tui_update_command_waits_for_a_running_task(updater: _Updater) -> None:
    app = _app()
    async with app.run_test() as pilot:
        busy = asyncio.get_running_loop().create_future()
        app._active_task = cast("Worker[None]", busy)
        await _type(pilot, "/update")
        await pilot.press("enter")
        await pilot.pause()
        assert tui_design().words["task_running"] in _log_text(app)
        assert updater.plans == []
        app._active_task = None
        busy.cancel()


async def test_tui_update_command_notice_once_a_day(
    updater: _Updater, tmp_path: Path
) -> None:
    app = _app(check_updates=True)
    async with app.run_test() as pilot:
        await _settle(pilot, lambda: NOTICE in _log_text(app))
        assert NOTICE in _log_text(app)
    assert len(updater.plans) == 1

    again = _app(check_updates=True)
    async with again.run_test() as pilot:
        await pilot.pause(0.5)
        assert NOTICE not in _log_text(again)
    assert len(updater.plans) == 1  # read once today

    record = tmp_path / ".onex" / "update_check.json"
    data = json.loads(record.read_text())
    data["checked_at"] = time.time() - 25 * 3600
    record.write_text(json.dumps(data))
    later = _app(check_updates=True)
    async with later.run_test() as pilot:
        await _settle(pilot, lambda: NOTICE in _log_text(later))
        assert NOTICE in _log_text(later)
    assert len(updater.plans) == 2


@pytest.mark.parametrize("case", ["current", "offline"])
async def test_tui_update_command_notice_stays_silent(
    updater: _Updater, case: str
) -> None:
    if case == "current":
        updater.status = EnumOnexUpdateStatus.CURRENT
    else:
        updater.plan_error = "Could not read the latest onex version."
    app = _app(check_updates=True)
    async with app.run_test() as pilot:
        await _settle(pilot, lambda: len(updater.plans) == 1)
        await pilot.pause(0.3)
        text = _log_text(app)
        assert "is available" not in text
        assert "Could not read" not in text
    assert len(updater.plans) == 1


async def test_tui_update_command_notice_only_when_asked(updater: _Updater) -> None:
    app = _app()
    async with app.run_test() as pilot:
        await pilot.pause(0.5)
    assert updater.plans == []
