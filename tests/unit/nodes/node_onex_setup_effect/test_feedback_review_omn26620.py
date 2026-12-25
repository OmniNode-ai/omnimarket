# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Review findings on the action feedback (OMN-26620 AC27, AC28).

Each action is driven by the keys that run it, so a handler no key reaches
cannot pass for it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast

import pytest
from rich.text import Text
from textual.notifications import Notification
from textual.pilot import Pilot
from textual.widgets import Static
from textual.widgets._toast import Toast

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline

__all__ = ["offline"]

pytestmark = pytest.mark.unit

_TITLE = "Summarise the release notes"
_ANSWER = json.dumps(
    {"result": {"response": "done", "model_name": sup.QWEN, "metrics": {}}}
)


@pytest.fixture(autouse=True)
def _own_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))


class _Dashboard(sup.Backend):
    """A dashboard that is stopped, and starts or refuses to."""

    def __init__(
        self, *, fail: bool = False, delay: float = 0.0, hold: bool = False
    ) -> None:
        super().__init__(by_command={**sup.replies(), ("delegate", _TITLE): _ANSWER})
        self.refuse = fail
        self.slow = delay
        # a test that looks away while the job runs holds the command until it
        # has: a fixed delay is a race against a runner starved past it
        self.begun = asyncio.Event()  # the key's command has reached the backend
        self.release = asyncio.Event()
        self.held = hold

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("dashboard", "start"):
            self.begun.set()
            if self.held:
                await self.release.wait()
            await asyncio.sleep(self.slow)
            self.calls.append(argv)
            if self.refuse:
                return 1, "", "it did not start"
            return 0, json.dumps({"status": "success", "evidence": {}}), ""
        if argv[:2] == ("dashboard", "status"):
            return 0, json.dumps({"status": "success", "running": False}), ""
        if argv[:1] == ("delegate",):
            await asyncio.sleep(self.slow)
        return await super().capture(argv, stdin)


async def test_a_held_dashboard_start_waits_for_the_release() -> None:
    """The fake backend begins at once and ends only when released, so a test
    that looks away while the job runs does not depend on a fixed delay."""
    backend = _Dashboard(hold=True)
    job = asyncio.create_task(backend.capture(("dashboard", "start")))
    await asyncio.wait_for(backend.begun.wait(), timeout=5.0)
    await asyncio.sleep(0)
    assert not job.done()
    assert ("dashboard", "start") not in backend.calls
    backend.release.set()
    code, _, _ = await asyncio.wait_for(job, timeout=5.0)
    assert code == 0
    assert ("dashboard", "start") in backend.calls


def _toasts(the_app: OnexTui) -> str:
    return " ".join(
        f"{t._notification.title} {t._notification.message}"
        for t in the_app.screen.query(Toast)
    )


def _stay_unfocused(the_app: OnexTui) -> None:
    """Keep the window looked away from when a job ends.

    Textual sets the app focused again for any key it handles while it is not,
    so on a starved runner the "s" press can be handled after the test has
    looked away, and the end of the job then finds a focused window and writes
    no notification (omnimarket#7820, TUI Pilot split 2)."""
    notify = the_app._notify_desktop

    def _looked_away(what: str, *, ok: bool, started: float) -> None:
        the_app.app_focus = False
        notify(what, ok=ok, started=started)

    the_app.__dict__["_notify_desktop"] = _looked_away


# 1e-6: the success toast has expired before Textual mounts it, as on a runner
# starved for longer than its lifetime (Tests split 17, omnimarket#7705)
@pytest.mark.parametrize("lifetime", [None, 0.4, 1e-6])
@pytest.mark.parametrize("fail", [False, True])
async def test_the_dashboard_key_says_how_it_went(
    fail: bool, lifetime: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_notify_after_seconds", lambda: 0.0)
    backend = _Dashboard(fail=fail, delay=0.6, hold=True)
    the_app = sup.app(backend)
    if lifetime is not None:
        # a starved runner reads the screen after the success toast has gone
        monkeypatch.setitem(the_app._toasts._seconds, "success", lifetime)
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "dashboard")
        written: list[str] = []
        assert the_app._driver is not None
        monkeypatch.setattr(the_app._driver, "write", written.append)
        the_app.clear_notifications()
        # Textual times a toast from when it is raised, not drawn, so a runner
        # starved past its lifetime never draws it: keep each toast as it is put up
        raised: list[str] = []
        put_up = the_app.put_up_toast

        def _keep(note: Notification) -> None:
            raised.append(f"{note.title} {note.message}")
            put_up(note)

        monkeypatch.setattr(the_app, "put_up_toast", _keep)

        _stay_unfocused(the_app)
        await pilot.press("s")
        # a key that reaches a blurred app refocuses it (Textual), and on a
        # starved runner press() returns before the key is handled: look away
        # only once the key's command is running, or the late key undoes it
        await asyncio.wait_for(backend.begun.wait(), timeout=15.0)
        the_app.app_focus = False  # the user looks elsewhere while it runs
        backend.release.set()
        word = "Failed" if fail else "Done"
        # wait for the terminal notification, however loaded the runner is (a
        # fixed pause read the screen before a starved timer had written it)
        deadline = asyncio.get_running_loop().time() + 15.0
        # a success toast lives 3 s and a starved runner can read the screen
        # after it has gone, so keep what the screen showed while waiting
        said = ""
        while f"]777;notify;onex;{word}: Dashboard start" not in "".join(written):
            said = _toasts(the_app).strip() or said
            if asyncio.get_running_loop().time() >= deadline:
                break
            await pilot.pause(0.1)
        said = _toasts(the_app).strip() or said
        await sup.settle(pilot, 20)
        said = _toasts(the_app).strip() or said
        # the toast is a separate timer from the terminal notification: wait for
        # it too, so a starved runner does not read the screen before it is up
        while not said:
            if asyncio.get_running_loop().time() >= deadline:
                break
            await pilot.pause(0.1)
            said = _toasts(the_app).strip()
        said = said or " ".join(raised).strip()

        assert ("✓" in said) is not fail, said
        assert said, "no toast"
        out = "".join(written)
        assert f"]777;notify;onex;{word}: Dashboard start" in out, repr(out)


async def _chip_within(
    the_app: OnexTui, pilot: Pilot[int], seconds: float = 6.0
) -> list[str]:
    """The chip once it is drawn, however loaded the runner is (a fixed pause
    read the screen before a starved timer had fired, OMN-19998). A chip that is
    mounted and not yet painted reads as empty, so wait for its words too."""
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        await pilot.pause(0.1)
        chips = [
            sup.text_in(the_app, chip) for chip in the_app.screen.query("#job-chip")
        ]
        if any(chips) or asyncio.get_running_loop().time() >= deadline:
            return chips


async def _no_chip_within(
    the_app: OnexTui, pilot: Pilot[int], seconds: float = 12.0
) -> bool:
    deadline = asyncio.get_running_loop().time() + seconds
    while the_app.screen.query("#job-chip"):
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await pilot.pause(0.1)
    return True


async def test_a_slow_dashboard_start_has_a_chip() -> None:
    the_app = sup.app(_Dashboard(delay=5.0))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "dashboard")
        await pilot.press("s")
        assert await _chip_within(the_app, pilot), "no job chip while it starts"
        assert await _no_chip_within(the_app, pilot), "the chip outlived the start"


async def test_a_slow_delegation_switch_spins_on_its_running_step() -> None:
    """Amended 2026-12-05 (operator: one busy sign, then "live steps"): the
    switch and its heading say what runs, so the one spinner sits on the step
    that is running and the bottom line has no chip (AC27's spot-only case)."""
    backend = _Dashboard()
    the_app = sup.app(backend)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "delegation")
        backend.delay = 5.0
        await pilot.press("space")
        frames = tui_design().spinner.frames
        # poll for the spinner: a fixed pause read the steps before a starved
        # timer had drawn it
        deadline = asyncio.get_running_loop().time() + 6.0
        spinning = 0
        while not spinning and asyncio.get_running_loop().time() < deadline:
            await pilot.pause(0.1)
            steps = sup.text_in(the_app, the_app.screen.query_one("#dsteps"))
            spinning = sum(any(f in ln for f in frames) for ln in steps.splitlines())
        await pilot.pause(0.1)  # a chip mounted with the spinner is up by now
        chips = the_app.screen.query("#job-chip")
        assert not chips, chips
    assert spinning == 1


async def test_a_slow_task_has_a_chip_at_the_right_of_the_bottom_line() -> None:
    the_app = sup.app(_Dashboard(delay=5.0))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        for key in "hi":
            await pilot.press(key)
        await pilot.press("enter")

        chips = await _chip_within(the_app, pilot)

        assert chips, "no job chip while a task runs"
        frames = tui_design().spinner.frames
        assert any(frame in chips[0] for frame in frames), chips
        chip = the_app.screen.query_one("#job-chip")
        bottom = the_app.screen.query_one("#status")
        assert chip.region.y == bottom.region.bottom - 1, (chip.region, bottom.region)
        assert await _no_chip_within(the_app, pilot), "the chip outlived the task"


@pytest.mark.parametrize("words", ["Testing [/x] now", "Removing [bold] model"])
async def test_a_note_with_brackets_survives_the_spinner(words: str) -> None:
    the_app = sup.app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        screen = cast(cli_tui.ModelPickScreen, the_app.screen)
        note = screen.query_one(screen.NOTE, Static)
        note.display = True
        note.update(Text(words))

        job = cli_tui._slow_job(screen, "job_working", lambda: note)
        await pilot.pause(0.9)

        assert str(note.render()).endswith(words), str(note.render())
        job.stop()
        await pilot.pause()
        assert str(note.render()) == words


async def test_two_jobs_on_one_screen_share_one_chip() -> None:
    the_app = sup.app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        screen = the_app.screen

        first = cli_tui._slow_job(screen, "job_testing", lambda: None)
        second = cli_tui._slow_job(screen, "job_removing", lambda: None)
        await pilot.pause(0.9)
        assert len(screen.query("#job-chip")) == 1
        assert "removing" in sup.text_in(the_app, screen.query_one("#job-chip"))

        second.stop()
        await pilot.pause(0.4)
        assert len(screen.query("#job-chip")) == 1, "a job still runs"
        assert "testing" in sup.text_in(the_app, screen.query_one("#job-chip"))

        first.stop()
        await pilot.pause()
        assert not screen.query("#job-chip")


@pytest.mark.parametrize("action", ["docker_start", "docker_stop"])
async def test_a_docker_failure_toast_names_one_fix(
    action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def start_stack() -> tuple[int, str, str]:
        return 1, "no space left", ""

    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_setup_effect.cli_stack.start_stack", start_stack
    )
    the_app = sup.app(sup.Backend(fail=(("stack",),)))
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        the_app.clear_notifications()

        await getattr(the_app, action)()
        await sup.settle(pilot)

        said = " ".join(_toasts(the_app).split())
        assert said.lower().endswith(("press s to retry.", "then press s.")), said
        assert "onex doctor" not in said, said


async def test_a_key_handled_after_looking_away_still_ends_with_a_notification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A late key refocuses the window; the helper looks away again at the end."""
    the_app = sup.app(_Dashboard(fail=False, delay=0.0))
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        assert the_app._driver is not None
        written: list[str] = []
        monkeypatch.setattr(the_app._driver, "write", written.append)
        _stay_unfocused(the_app)
        the_app.app_focus = False
        await pilot.press("x")  # handled after the blur, as on a starved runner
        assert the_app.app_focus is True
        the_app._notify_desktop("Dashboard start", ok=True, started=0.0)
        assert "]777;notify;" in "".join(written)
