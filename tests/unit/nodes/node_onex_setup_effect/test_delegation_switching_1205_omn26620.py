"""The Delegation switch while it runs (OMN-26620, operator 2026-12-05).

Turning delegation on showed four busy signs for one action: "switching..." in
the switch, "Delegation's state is not read yet (switching...)" beside it, a
"working..." line under it and a "working" chip in the bottom line (picture of
2026-12-05 20:45). The operator chose one busy sign, then "knob slides, live
steps, done moment ... make it interactive and modern, more contrast".

  W1  no job chip in the bottom line while the switch runs.
  W2  no "working..." line; the one spinner is on the step that is running.
  W3  the heading says which way it is switching, not "not read yet".
  M1  the knob slides inside the switch while it runs, with no word there.
  M2  the steps are the real ones: Claude Code checked (on only), the onex
      command run, the new state read; done, running, waiting.
  M3  done: every step ticked and the heading says the new state with a tick,
      for done_seconds; then the steps fold away and the tick goes.
  M4  a switch that did not land marks the running step failed; the steps stay.
  C1  borders and switch tracks stand out from the page: 3:1 at least
      (WCAG 1.4.11), and every word on a track keeps 4.5:1.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import cast

import pytest
from rich.text import Text
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say as shell_say
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import DelegationState
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup

_SIZE = (140, 40)
_HAS = {"prompt_hook": "installed"}


def _ready() -> Callable[[], Awaitable[tuple[str, str]]]:
    async def answer() -> tuple[str, str]:
        return "ready", ""

    return answer


async def _hold_a_switch(
    pilot: Pilot[int],
    the_app: cli_tui.OnexTui,
    lands: DelegationState | None = None,
    said: str = "",
) -> asyncio.Event:
    """Press space on the Delegation tab with the onex command held until the
    gate opens. ``lands`` is the state the command leaves (None: unchanged);
    ``said`` is what the command's run says (a failed one starts with the
    failed glyph, as apply_delegation writes it)."""
    gate = asyncio.Event()

    async def apply(_choice: object) -> Text:
        await gate.wait()
        if lands is not None:
            cast(cli_tui.DelegationScreen, the_app.screen).show_state(lands, dict(_HAS))
        return Text(said)

    vars(the_app)["claude_code"] = _ready()
    vars(the_app)["apply_delegation"] = apply
    await sup.start(pilot)
    await sup.command(pilot, "delegation")
    assert isinstance(the_app.screen, cli_tui.DelegationScreen)
    await pilot.press("space")
    await pilot.pause(tui_design().feedback.slow_seconds + 0.5)
    return gate


def _words(the_app: cli_tui.OnexTui, selector: str) -> str:
    return str(the_app.screen.query_one(selector).render())


def _frames() -> tuple[str, ...]:
    return tuple(tui_design().spinner.frames)


def _spins(words: str) -> bool:
    return any(frame in words for frame in _frames())


def _knob_at(the_app: cli_tui.OnexTui) -> int:
    drawn = the_app.screen.query_one("#dturn", cli_tui._BoxSwitch).drawn.plain
    return drawn.splitlines()[1].index(shell_say("switch_knob"))


def _steps(the_app: cli_tui.OnexTui) -> list[str]:
    steps = the_app.screen.query_one("#dsteps")
    if not steps.display:
        return []
    lines = _words(the_app, "#dsteps").splitlines()
    return [line.strip() for line in lines if line.strip()]


@pytest.mark.parametrize(
    ("start", "said"),
    [("off", "Turning delegation on…"), ("hook", "Turning delegation off…")],
)
async def test_the_switch_says_it_is_busy_once(start: str, said: str) -> None:
    """W1, W2, W3."""
    the_app = sup.app(delegation=start)
    async with the_app.run_test(size=_SIZE) as pilot:
        gate = await _hold_a_switch(pilot, the_app)
        chips = [
            str(c.render()) for c in the_app.screen.query("#job-chip") if c.display
        ]
        shown = sup.screen_text(the_app)
        head = _words(the_app, "#dsays-head")
        steps = _steps(the_app)
        gate.set()
        await sup.settle(pilot)
    assert not chips, chips  # W1: a chip as well as the switch
    # W2 ("1 not working" in the summary line is a model's state, not this).
    assert "working…" not in shown, shown
    assert len([s for s in steps if _spins(s)]) == 1, steps
    assert not _spins(head), head  # W2: one spinner, on the step
    assert head.strip() == said, head  # W3
    assert "not read yet" not in shown, shown


async def test_the_knob_slides_while_the_switch_runs() -> None:
    """M1."""
    the_app = sup.app(delegation="off")
    async with the_app.run_test(size=_SIZE) as pilot:
        gate = await _hold_a_switch(pilot, the_app)
        seen = set()
        for _ in range(6):
            seen.add(_knob_at(the_app))
            await pilot.pause(tui_design().spinner.frame_seconds * 2)
        drawn = the_app.screen.query_one("#dturn", cli_tui._BoxSwitch).drawn.plain
        gate.set()
        await sup.settle(pilot)
    assert len(seen) >= 3, seen
    assert "switching" not in drawn, drawn


@pytest.mark.parametrize(
    ("start", "wanted"),
    [
        (
            "off",
            [
                # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
                ("done", "Checking Claude Code"),
                ("spin", "Turning on the onex plugin"),
                ("wait", "Checking it worked"),
            ],
        ),
        (
            "hook",
            [
                ("spin", "Turning off the onex plugin"),
                ("wait", "Checking it worked"),
            ],
        ),
    ],
)
async def test_the_real_steps_show_while_it_runs(
    start: str, wanted: list[tuple[str, str]]
) -> None:
    """M2."""
    the_app = sup.app(delegation=start)
    async with the_app.run_test(size=_SIZE) as pilot:
        gate = await _hold_a_switch(pilot, the_app)
        steps = _steps(the_app)
        gate.set()
        await sup.settle(pilot)
    glyphs = tui_design().glyphs
    marks = {"done": (glyphs.done,), "spin": _frames(), "wait": ("·",)}
    assert [s.split(" ", 1)[-1] for s in steps] == [w for _, w in wanted], steps
    for line, (state, _) in zip(steps, wanted, strict=True):
        assert line.split(" ", 1)[0] in marks[state], (line, state)


async def test_a_switch_that_lands_ticks_every_step_then_folds_them() -> None:
    """M3."""
    the_app = sup.app(delegation="off")
    async with the_app.run_test(size=_SIZE) as pilot:
        gate = await _hold_a_switch(pilot, the_app, lands="hook")
        gate.set()
        await sup.settle(pilot, 8)
        steps = _steps(the_app)
        head = _words(the_app, "#dsays-head")
        await pilot.pause(tui_design().delegation.done_seconds + 0.3)
        later_steps = _steps(the_app)
        later_head = _words(the_app, "#dsays-head")
    done = tui_design().glyphs.done
    assert steps, steps
    assert all(s.startswith(done) for s in steps), steps
    assert head.strip() == f"{done} Delegation is on", head
    assert not later_steps, later_steps
    assert later_head.strip() == "Delegation is on", later_head


@pytest.mark.parametrize(
    ("said", "step"),
    [
        # the onex command failed: its step is marked
        (
            f"{tui_design().glyphs.failed} not turned on",
            # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
            "Turning on the onex plugin",
        ),
        # it ran, but the state read is not what was asked: the read is marked
        ("", "Checking it worked"),
    ],
)
async def test_a_switch_that_did_not_land_marks_the_step_that_failed(
    said: str, step: str
) -> None:
    """M4."""
    the_app = sup.app(delegation="off")
    async with the_app.run_test(size=_SIZE) as pilot:
        gate = await _hold_a_switch(pilot, the_app, lands=None, said=said)
        gate.set()
        await sup.settle(pilot, 8)
        await pilot.pause(tui_design().delegation.done_seconds + 0.3)
        steps = _steps(the_app)
        head = _words(the_app, "#dsays-head")
    failed = tui_design().glyphs.failed
    assert f"{failed} {step}" in steps, steps
    assert sum(s.startswith(failed) for s in steps) == 1, steps
    assert tui_design().glyphs.done not in head, head


def _contrast(a: str, b: str) -> float:
    def light(colour: str) -> float:
        parts = [int(colour.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4)]
        lin = [
            p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts
        ]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    high, low = sorted((light(a), light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", ["onex-dark", "onex-light"])
async def test_borders_and_switches_stand_out(theme: str) -> None:
    """C1: onex-light is measured on white, the ground most light terminals have."""
    the_app = sup.app(delegation="hook")
    async with the_app.run_test(size=_SIZE) as pilot:
        await sup.start(pilot, theme)
        await sup.command(pilot, "delegation")
        screen = the_app.screen
        assert isinstance(screen, cli_tui.DelegationScreen)
        found = the_app.get_css_variables()
        paints = (screen.toggle_paint(True), screen.toggle_paint(False))
    ground = "#000000" if theme == "onex-dark" else "#FFFFFF"
    hexes = re.compile(r"^#[0-9A-Fa-f]{6}$")
    assert hexes.match(found["border"]), found["border"]
    assert _contrast(found["border"], ground) >= 3.0, found["border"]
    for paint in paints:
        assert _contrast(paint["track"], ground) >= 3.0, paint
        assert _contrast(paint["ink"], paint["track"]) >= 4.5, paint
        assert _contrast(paint["knob"], paint["track"]) >= 3.0, paint
