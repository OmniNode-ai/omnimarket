# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC196 and AC197 on the screen: where a task is, and its answer as it grows.

``onex delegate`` tells its step, its model and what the model has written so far. The
line under the task shows the step; the text stands above it, marked "checking", until
the quality check has passed.

Failure modes:
  R1  the line shows made-up words, not the step the run is at.
  R2  it names no model, or still the one that was asked before.
  R3  it shows no tokens, or an estimate as if it were measured.
  R4  a long model name pushes "esc cancel" out of an 80-column window.
  R5  a log line of the command takes the place of the real step.
  R6  the next task starts with the last step of the one before.
  R7  a last tick after every screen is gone raises an error.
  W1  the answer is not on the screen before the run ends.
  W2  half an answer stands there without its mark, or a checked one keeps it.
  W3  a refused answer stays beside the sentence that refuses it.
  W4  the first model's text stays when another model is asked.
  W5  Esc leaves half an answer behind.
  W6  a control character in the text reaches the terminal.
  W7  a long answer grows below the screen, where nobody sees it.
  W8  someone who reads further up is pulled down by each new word.
  W9  a window made smaller while a task runs loses the running line.
  W10 the first task after the welcome page has one row, so its question and its
      answer cannot be read while it runs.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable

import pytest
from textual.pilot import Pilot
from textual.widgets import Static

from omnimarket.handlers.run_progress import RunProgress
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, OutputPane
from tests.unit.nodes.node_onex_setup_effect.dplus_support import screen_text
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_cancel import (
    _ask,
    _log,
    _status,
)

__all__ = ["pytestmark"]

pytestmark = pytest.mark.unit

MODEL = "house-model:8b"
SECOND = "third-model"
HALF = "The function adds"
ANSWER = f"{HALF} two numbers."
OTHER = "It returns the sum."


def _document(**result: object) -> str:
    return json.dumps({"run_id": "06dab229-ccef-47c0", "result": result})


DONE = _document(response=ANSWER, model_name=MODEL, metrics={"output_tokens": 57})
REFUSED = _document(terminal_failure_reason="quality_gate_refused", model_name=MODEL)


class _Tells:
    """The onex command; what it tells while it runs is in the test's hands."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.tell: Callable[[RunProgress], None] = print
        self.log: Callable[[str], None] = print
        self.ends = asyncio.Event()
        self.result = (0, DONE, "")

    async def capture_live(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
        hear: Callable[[RunProgress], None] | None = None,
    ) -> tuple[int, str, str]:
        assert hear is not None
        self.tell, self.log = hear, emit
        self.calls.append(argv)
        await self.ends.wait()
        self.ends.clear()
        return self.result

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        return 0, "", ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        return 0

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return 0


def _tui(runner: _Tells) -> OnexTui:
    return OnexTui(root=_root, runner=runner, load_status=_status)


def _line(the_app: OnexTui) -> str:
    return str(the_app.query_one("#activity", Static).render())


async def _running(pilot: Pilot[int], runner: _Tells) -> None:
    before = len(runner.calls)
    await _ask(pilot, "what does add do?")
    for _ in range(60):
        await pilot.pause(0.05)
        if len(runner.calls) > before:
            return
    raise AssertionError("the task did not start")


async def _told(pilot: Pilot[int], runner: _Tells, now: RunProgress) -> None:
    runner.tell(now)
    await pilot.pause(0.25)


async def _ended(pilot: Pilot[int], the_app: OnexTui, runner: _Tells) -> None:
    runner.ends.set()
    for _ in range(60):
        await pilot.pause(0.05)
        if not the_app.query_one("#activity", Static).display:
            break
    await pilot.pause(0.1)


#: What the command tells, the words the line has for it, and its tokens.
STEPS = [
    (RunProgress("choosing"), "Choosing a model", ""),
    (RunProgress("asking", MODEL), f"Asking {MODEL}", ""),
    (
        RunProgress("thinking", MODEL, "", 12, True),
        f"{MODEL} is thinking",
        "about 12 tokens",
    ),
    (
        RunProgress("writing", MODEL, "The", 1, True),
        f"{MODEL} is writing",
        "about 1 token ",
    ),
    (
        RunProgress("writing", MODEL, HALF, 1240, True),
        f"{MODEL} is writing",
        "about 1240 tokens",
    ),
    (
        RunProgress("checking", MODEL, ANSWER, 57),
        f"Checking the answer from {MODEL}",
        " 57 tokens",
    ),
    (RunProgress("asking", SECOND), f"Asking {SECOND}", ""),
]


@pytest.mark.parametrize("size", [(80, 24), (130, 38)], ids=["80x24", "130x38"])
async def test_ac197_the_line_names_step_model_time_and_tokens(
    size: tuple[int, int],
) -> None:
    """R1, R2, R3: read after each event."""
    runner = _Tells()
    the_app = _tui(runner)
    async with the_app.run_test(size=size) as pilot:
        await _running(pilot, runner)
        for now, words, tokens in STEPS:
            await _told(pilot, runner, now)
            line = _line(the_app)
            assert f" {words}…" in line
            assert re.search(r"… \d+s · ", line), line
            assert tokens in line
            assert ("token" in line, "about" in line) == (bool(tokens), now.about), line
            assert "esc cancel" in line
            other = MODEL if now.model == SECOND else SECOND
            assert other not in line
        await _ended(pilot, the_app, runner)


async def test_ac197_a_long_model_name_leaves_room_for_the_rest() -> None:
    """R4."""
    runner = _Tells()
    the_app = _tui(runner)
    name = "acme/" + "very-long-model-name-" * 4 + "end"
    async with the_app.run_test(size=(80, 24)) as pilot:
        await _running(pilot, runner)
        await _told(pilot, runner, RunProgress("checking", name, ANSWER, 1240))
        rows = [row for row in screen_text(the_app).splitlines() if "Checking" in row]
        assert len(rows) == 1
        assert "1240 tokens · esc cancel" in rows[0]
        assert "acme/very" in rows[0]
        assert "end…" in rows[0]
        await _ended(pilot, the_app, runner)


async def test_ac197_a_log_line_is_not_the_step_and_the_next_task_starts_anew() -> None:
    """R5, R6."""
    runner = _Tells()
    the_app = _tui(runner)
    async with the_app.run_test(size=(130, 38)) as pilot:
        await _running(pilot, runner)
        await _told(pilot, runner, RunProgress("asking", MODEL))
        runner.log("dispatching: run 06dab229")
        await pilot.pause(0.25)
        assert f"Asking {MODEL}…" in _line(the_app)
        assert "dispatching" not in screen_text(the_app)
        await _ended(pilot, the_app, runner)

        await _running(pilot, runner)
        await pilot.pause(0.25)
        assert "Asking" not in _line(the_app)
        await _ended(pilot, the_app, runner)


def test_ac197_a_tick_after_every_screen_is_gone_is_quiet() -> None:
    """R7: the timer can fire once more while onex is closing."""
    the_app = _tui(_Tells())
    the_app._task_started = 0.0
    the_app._render_activity()


async def test_ac196_the_answer_grows_on_the_screen_until_it_is_checked() -> None:
    """W1, W2, W6."""
    runner = _Tells()
    the_app = _tui(runner)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await _running(pilot, runner)
        await _told(pilot, runner, RunProgress("writing", MODEL, "The \x1b[31mfun", 2))
        assert "The [31mfun" in _log(the_app)
        assert "\x1b" not in _log(the_app)

        await _told(pilot, runner, RunProgress("writing", MODEL, HALF, 4, True))
        shown = screen_text(the_app)
        assert HALF in shown
        assert "[31m" not in shown
        rows = shown.splitlines()
        at = next(number for number, row in enumerate(rows) if HALF in row)
        assert "checking" in rows[at - 1]

        await _ended(pilot, the_app, runner)
        assert _log(the_app).count(HALF) == 1
        assert ANSWER in _log(the_app)
        assert "checking" not in screen_text(the_app)


async def test_ac196_a_refused_answer_gives_way_to_its_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W3, also while onex still notes that the model did not work."""
    runner = _Tells()
    runner.result = (1, REFUSED, "")
    the_app = _tui(runner)
    beside: list[str] = []

    async def notes(*_: object) -> None:
        await asyncio.sleep(0.2)
        beside.append(_log(the_app))

    monkeypatch.setattr(the_app, "_mark_not_working", notes)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await _running(pilot, runner)
        await _told(pilot, runner, RunProgress("checking", MODEL, ANSWER, 57))
        assert ANSWER in screen_text(the_app)
        await _ended(pilot, the_app, runner)
        for shown in (*beside, _log(the_app)):
            assert HALF not in shown
            assert "no answer passed its quality check" in shown
        assert beside


async def test_ac196_a_second_model_starts_with_an_empty_answer() -> None:
    """W4."""
    runner = _Tells()
    the_app = _tui(runner)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await _running(pilot, runner)
        await _told(pilot, runner, RunProgress("checking", MODEL, ANSWER, 57))
        await _told(pilot, runner, RunProgress("asking", SECOND))
        assert HALF not in _log(the_app)
        assert "checking" not in screen_text(the_app)
        await _told(pilot, runner, RunProgress("writing", SECOND, OTHER, 5, True))
        assert OTHER in screen_text(the_app)
        assert HALF not in _log(the_app)
        await _ended(pilot, the_app, runner)


async def test_ac196_esc_leaves_no_half_answer() -> None:
    """W5."""
    runner = _Tells()
    the_app = _tui(runner)
    async with the_app.run_test(size=(100, 30)) as pilot:
        await _running(pilot, runner)
        await _told(pilot, runner, RunProgress("writing", MODEL, HALF, 4, True))
        assert HALF in screen_text(the_app)
        await pilot.press("escape")
        await pilot.pause(0.25)
        assert "cancelled after" in _log(the_app)
        assert HALF not in _log(the_app)
        assert "checking" not in screen_text(the_app)


def _points(count: int) -> str:
    return "\n\n".join(f"Point {number}." for number in range(1, count + 1))


async def test_ac196_a_long_answer_is_followed_as_it_grows() -> None:
    """W7, W8, W9, W10."""
    runner = _Tells()
    the_app = _tui(runner)
    async with the_app.run_test(size=(130, 38)) as pilot:
        await _running(pilot, runner)
        await pilot.pause(0.2)
        assert "what does add do?" in screen_text(the_app)
        for count in (10, 40):
            now = RunProgress("writing", MODEL, _points(count), count, True)
            await _told(pilot, runner, now)
            assert f"Point {count}." in screen_text(the_app)
            assert "is writing…" in screen_text(the_app)

        await pilot.resize_terminal(80, 24)
        await pilot.pause(0.3)
        assert "Point 40." in screen_text(the_app)
        assert "is writing…" in screen_text(the_app)

        the_app.query_one("#output", OutputPane).scroll_home(animate=False)
        await pilot.pause(0.2)
        assert "Point 1." in screen_text(the_app)
        now = RunProgress("writing", MODEL, _points(60), 60, True)
        await _told(pilot, runner, now)
        assert "Point 1." in screen_text(the_app)
        assert "Point 60." not in screen_text(the_app)
        await _ended(pilot, the_app, runner)
