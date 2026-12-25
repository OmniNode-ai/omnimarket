# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every action says how it went, in a toast at the top right (OMN-26620 AC27).

Each action runs once against a backend that succeeds and once against one that
fails: a handler that reported success after a failed call fails its failure
case.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import cast

import pytest
from textual.pilot import Pilot
from textual.widgets import Button
from textual.widgets._toast import Toast

from omnimarket.handlers.model_removal_undo import ModelRemovalSnapshot, _Reading
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import RemovalUndo
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    ModelPickScreen,
    ModelTuiDelegationChoice,
    ModelTuiSetupChoice,
    OnexTui,
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline

__all__ = ["offline"]

pytestmark = pytest.mark.unit

_TITLE = "Summarise the release notes"
_PASSED = json.dumps({"provider": "openrouter", "model": sup.AION2, "status": "passed"})
_FAILED = json.dumps(
    {
        "provider": "openrouter",
        "model": sup.AION2,
        "status": "failed",
        "reason": "http 500",
    }
)
_ANSWER = json.dumps(
    {"result": {"response": "done", "model_name": sup.QWEN, "metrics": {}}}
)


def _app(*, fail: bool, delay: float = 0.0, own_times: bool = False) -> OnexTui:
    """``own_times``: toasts go after onex's own 3 to 8 seconds. In the other tests they
    stay a minute, for a busy machine may take longer than that to get to the look."""
    replies = {
        **sup.replies(),
        ("models", "test"): _FAILED if fail else _PASSED,
        ("delegate", _TITLE): _ANSWER,
        ("dashboard", "start"): json.dumps(
            {"status": "failed" if fail else "success", "evidence": {"url": "u"}}
        ),
    }
    heads = (
        ("models", "first"),
        ("models", "remove"),
        ("models", "add"),
        ("models", "add-model"),
        ("delegation",),
        ("delegate",),
        ("dashboard", "start"),
        ("logout",),
    )
    made = sup.app(
        sup.Backend(by_command=replies, fail=heads if fail else (), delay=delay)
    )
    if not own_times:
        made._toasts._seconds = dict.fromkeys(made._toasts._seconds, 60.0)
    return made


def _toast_words(the_app: OnexTui) -> list[tuple[str, str]]:
    """(kind, words) of each toast on the screen on top."""
    found = []
    for toast in the_app.screen.query(Toast):
        kinds = [
            k
            for k in ("success", "info", "warning", "error")
            if toast.has_class(f"-{k}")
        ]
        note = toast._notification
        found.append((kinds[-1] if kinds else "", f"{note.title} {note.message}"))
    return found


Act = Callable[[OnexTui, Pilot[int]], Awaitable[object]]


async def _test_model(app: OnexTui, pilot: Pilot[int]) -> None:
    await app.test_models_of("openrouter")


async def _save_key(app: OnexTui, pilot: Pilot[int]) -> None:
    choice = ModelTuiSetupChoice(provider="openrouter", url=None, models=(sup.AION2,))
    await app.apply_setup((choice,), progress=lambda *_: None)


async def _use_first(app: OnexTui, pilot: Pilot[int]) -> None:
    await app.apply_model(("openrouter", sup.AION2, ""))


async def _remove(app: OnexTui, pilot: Pilot[int]) -> None:
    entry = next(e for e in sup.selection().entries if e.model_id == sup.AION3)
    await app.remove_model(entry)


async def _delegation(app: OnexTui, pilot: Pilot[int]) -> None:
    words = tui_design().delegation
    await app.apply_delegation(ModelTuiDelegationChoice(on=True, commands=words.enable))


async def _dashboard(app: OnexTui, pilot: Pilot[int]) -> None:
    await sup.command(pilot, "dashboard")
    cast(DashboardScreen, app.screen).action_start()


async def _docker(app: OnexTui, pilot: Pilot[int]) -> None:
    await app.docker_start()


async def _task(app: OnexTui, pilot: Pilot[int]) -> None:
    await app._delegate(_TITLE)


async def _sign_out(app: OnexTui, pilot: Pilot[int]) -> None:
    await app._run_sign_in("logout")


_ACTIONS: dict[str, Act] = {
    "test_model": _test_model,
    "save_key": _save_key,
    "use_first": _use_first,
    "remove": _remove,
    "delegation": _delegation,
    "dashboard": _dashboard,
    "docker": _docker,
    "task": _task,
    "sign_out": _sign_out,
}


@pytest.mark.parametrize("outcome", ["success", "failure"])
@pytest.mark.parametrize("action", list(_ACTIONS))
async def test_feedback(
    action: str, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail = outcome == "failure"

    async def start_stack() -> tuple[int, str, str]:
        return (1, "no space left", "") if fail else (0, "", "")

    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_setup_effect.cli_stack.start_stack", start_stack
    )
    the_app = _app(fail=fail)
    async with the_app.run_test(size=(140, 40), notifications=True) as pilot:
        await sup.start(pilot)
        the_app.clear_notifications()
        await sup.settle(pilot)

        await _ACTIONS[action](the_app, pilot)
        await sup.settle(pilot)
        await sup.until(pilot, lambda: bool(_toast_words(the_app)))
        said = _toast_words(the_app)

    assert said, f"{action} gave no toast"
    kinds = {kind for kind, _ in said}
    if fail:
        assert kinds & {"warning", "error"}, said
        assert "success" not in kinds, said
    else:
        assert kinds <= {"success", "info"}, said
    glyphs = {"success": "✓", "info": "\u2139", "warning": "!", "error": "✕"}
    assert all(glyphs[kind] in words for kind, words in said), said


@pytest.mark.parametrize("action", list(_ACTIONS))
async def test_error_toast_has_fix(
    action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure toast says what failed and one thing to do about it."""

    async def start_stack() -> tuple[int, str, str]:
        return 1, "no space left", ""

    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_setup_effect.cli_stack.start_stack", start_stack
    )
    the_app = _app(fail=True)
    async with the_app.run_test(size=(140, 40), notifications=True) as pilot:
        await sup.start(pilot)
        the_app.clear_notifications()
        await _ACTIONS[action](the_app, pilot)
        await sup.settle(pilot)
        bad = [w for k, w in _toast_words(the_app) if k in ("warning", "error")]

    assert bad, f"{action} gave no failure toast"
    # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees): the Delegation card says why
    # and what to do; its toast says only that it was not turned on.
    if action == "delegation":
        assert all("Delegation was not turned" in words for words in bad), bad
        return
    fixes = (
        "try",
        "again",
        "check",
        "run ",
        "press",
        "open",
        "add ",
        "test it",
        "remove its",
    )
    for words in bad:
        assert any(fix in words.lower() for fix in fixes), words


async def test_fourth_toast_drops_oldest_non_error() -> None:
    the_app = _app(fail=False)
    async with the_app.run_test(size=(140, 40), notifications=True) as pilot:
        await sup.start(pilot)
        the_app.clear_notifications()
        the_app.toast("first error", "error")
        the_app.toast("older note", "info")
        the_app.toast("newer note", "success")
        the_app.toast("fourth", "warning")
        await sup.settle(pilot)
        words = " ".join(w for _, w in _toast_words(the_app))

        assert len(_toast_words(the_app)) == 3, words
        assert "older note" not in words
        assert all(w in words for w in ("first error", "newer note", "fourth"))

        # Errors are never pushed out, and never more than three are shown.
        the_app.toast("second error", "error")
        the_app.toast("third error", "error")
        the_app.toast("fourth error", "error")
        await sup.settle(pilot)
        shown = _toast_words(the_app)
        assert [k for k, _ in shown] == ["error"] * 3, shown
        assert "first error" in " ".join(w for _, w in shown)

        # Esc clears the errors, and the one that waited is shown.
        await pilot.press("escape")
        await sup.settle(pilot)
        assert [w for _, w in _toast_words(the_app) if "fourth error" in w]


async def test_toast_times_and_place() -> None:
    the_app = _app(fail=False, own_times=True)
    async with the_app.run_test(size=(140, 40), notifications=True) as pilot:
        await sup.start(pilot)
        the_app.clear_notifications()
        for kind in ("success", "info", "warning"):
            the_app.toast(kind, kind)
        times = {n.message.split()[-1]: n.timeout for n in the_app._notifications}
        assert times == {"success": 3.0, "info": 5.0, "warning": 8.0}
        await sup.settle(pilot)
        for toast in the_app.screen.query(Toast):
            assert toast.has_class("dp-toast")
            assert toast.region.right >= 137, toast.region
            # Amended 2026-12-06 (OMN-26620, operator screenshot: W4): toasts sit
            # bottom right, above the hint line, so they never cover the header.
            assert toast.region.y >= 20, toast.region
        the_app.clear_notifications()
        the_app.toast("stays", "error")
        (only,) = list(the_app._notifications)
        assert only.timeout > 3600


def _chip_in_place(the_app: OnexTui) -> bool:
    """The chip is drawn on the hint's line: a starved runner adds the widget
    before its layout pass has placed it."""
    chips = list(the_app.screen.query("#job-chip"))
    hints = list(the_app.screen.query("#hint"))
    return bool(
        chips
        and hints
        and chips[0].region.y == hints[0].region.y
        and sup.text_in(the_app, chips[0])
    )


async def test_a_slow_action_shows_a_spinner_and_a_job_chip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    the_app = _app(fail=False)
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        assert not the_app.screen.query("#job-chip")
        cast(sup.Backend, the_app._runner).delay = 5.0

        loop = asyncio.get_running_loop()
        pressed = loop.time()
        await pilot.press("t")
        await pilot.pause(0.1)
        early = bool(the_app.screen.query("#job-chip"))
        # A starved runner may return from the pause after 400 ms: only a chip
        # drawn before the threshold has passed breaks the rule.
        assert not early or loop.time() - pressed >= 0.4, "shown before 400 ms"
        assert await sup.until(pilot, lambda: _chip_in_place(the_app)), (
            "no job chip on the hint line while the action runs"
        )

        chip = sup.one(the_app, "#job-chip")
        hint = sup.one(the_app, "#hint")
        frames = tui_design().spinner.frames
        words = sup.text_in(the_app, chip)
        assert chip.region.y == hint.region.y, (chip.region, hint.region)
        assert chip.region.right >= hint.region.right - 1
        assert any(f in words for f in frames), words
        note = sup.text_in(
            the_app, sup.one(the_app, cast(ModelPickScreen, the_app.screen).NOTE)
        )
        assert any(f in note for f in frames), note

        assert await sup.until(
            pilot, lambda: not the_app.screen.query("#job-chip"), seconds=12.0
        ), "the chip outlived the action"


async def test_docker_shows_its_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import threading

    # Amended 2026-12-08 (OMN-26620 amendment 24, AC161): the start runs as
    # `onex stack start` in a worker thread, so the gate is a thread's event.
    gate = threading.Event()

    async def start_stack() -> tuple[int, str, str]:
        await asyncio.to_thread(gate.wait, 30)
        return 0, "", ""

    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_setup_effect.cli_stack.start_stack", start_stack
    )
    the_app = _app(fail=False)
    async with the_app.run_test(size=(80, 24), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "docker")
        await pilot.press("s")
        await pilot.pause(0.8)
        steps = sup.one(the_app, "#docker-steps")
        shown = sup.text_in(the_app, steps)
        assert len([x for x in shown.splitlines() if x.strip()]) == 3, shown
        assert "✓" in shown, shown
        assert sup.one(the_app, "#job-chip")
        gate.set()
        await sup.settle(pilot)
        assert not steps.display
        assert not the_app.screen.query("#job-chip")
        assert _toast_words(the_app), "docker start gave no toast"


class _Undo(RemovalUndo):
    """Stands in for the stores: what is read, sealed and put back."""

    def __init__(self, *, changed: bool = False) -> None:
        self.changed = changed
        self.seen: list[tuple[str, object]] = []

    def take(
        self, names: Sequence[str], connection_ids: Sequence[str]
    ) -> ModelRemovalSnapshot:
        snapshot = ModelRemovalSnapshot(
            names=tuple(names),
            connection_ids=tuple(connection_ids),
            before=_Reading(providers=(), rows=(), files=()),
        )
        self.seen.append(("take", snapshot))
        return snapshot

    def seal(self, snapshot: ModelRemovalSnapshot) -> None:
        self.seen.append(("seal", snapshot))

    def put_back(self, snapshot: ModelRemovalSnapshot) -> bool:
        self.seen.append(("put_back", snapshot))
        return not self.changed


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("page", ["model", "config"])
async def test_u_undoes_the_removal(page: str, changed: bool) -> None:
    the_app = _app(fail=False)
    undo = _Undo(changed=changed)
    the_app.removal_undo = undo
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, page)
        await pilot.press("x")
        await sup.settle(pilot)
        the_app.screen.query_one("#rm-yes", Button).press()
        await sup.settle(pilot, 20)
        said = " ".join(words for _, words in _toast_words(the_app))
        assert "Press u within 8 s to undo." in said, said

        await pilot.press("u")
        await sup.settle(pilot, 20)

        steps = [step for step, _ in undo.seen]
        assert steps == ["take", "seal", "put_back"], undo.seen
        assert len({repr(snapshot) for _, snapshot in undo.seen}) == 1
        said_after = _toast_words(the_app)
        if changed:
            assert any(k == "error" and "Not undone" in w for k, w in said_after)
        else:
            assert any(k == "success" and "put back" in w for k, w in said_after)

        # Once only.
        await pilot.press("u")
        await sup.settle(pilot)
        assert len(undo.seen) == 3


async def test_u_does_nothing_after_eight_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    the_app = _app(fail=False)
    undo = _Undo()
    the_app.removal_undo = undo
    now = [1000.0]
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        # Only the undo window's clock: asyncio and Textual keep their own.
        monkeypatch.setattr(cli_tui, "_now", lambda: now[0])
        await _remove(the_app, pilot)
        assert the_app.can_undo()
        now[0] += 8.1
        assert not the_app.can_undo()
        await the_app.undo_removal()

    assert "put_back" not in [step for step, _ in undo.seen]
