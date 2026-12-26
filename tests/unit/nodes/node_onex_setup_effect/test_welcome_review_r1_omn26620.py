# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620, independent screen review 2026-12-06 (findings R1-01, R1-02,
R1-10, R1-11, R1-12, R1-21): the welcome's colours, header folder, next-step
line, spacing and motion safety.

Failure modes this catches:
  R1-01  a yellow or gold role (the warning token, the fallback route colour,
         an ANSI yellow) is drawn on any page but the welcome's Faster results
         card; the empty-state lines ("no model set up", "No models set up")
         are drawn in a warning colour instead of the accent.
  R1-02  the header shows a path, not the last folder name; the name is cut
         at the front or mid-word; home and root read as an empty name; the
         name is cut without a closing "…" where it does not fit.
  R1-10  a setup state has no next-step line (nothing set up, a provider but
         no model, models but delegation off, all done, signed out); the line
         shows on the first launch only; it names a command that does not
         exist; it does not follow the state when the status is read again;
         it stays when a task was sent; it costs the prompt its place.
  R1-11  the line is flush left, in muted grey, or its command is not in the
         accent colour.
  R1-12  How it works sits closer under the cards than Setup guide sits under
         what is above it, at a size with room for both.
  R1-21  the motion's stop or a frame raises when the welcome's parts are not
         mounted, or while a dialog covers the welcome.
"""

from __future__ import annotations

import colorsys
import re
from pathlib import Path
from typing import Any

import pytest
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import NotificationStore
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import DelegationState
from omnimarket.nodes.node_onex_setup_effect.cli_theme import _TERMINAL_TOKENS
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    KeysScreen,
    ModelTuiStatus,
    OnexTui,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    screen_lines,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    Cell,
    same_colour,
    screen_cells,
    token,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

THEMES = ("onex-dark", "onex-light")
QWEN = "Qwen3.8-27B"
FOLDER = "omnimarket-onex003"
#: The five states the next-step line follows, and the words it says.
NEXT = {
    "none": "Start here: type /config to add a provider and its key.",
    "provider": "Next: type /model to choose which models onex tries first.",
    "models": "Next: type /delegation and turn it on, so Claude Code can use your models.",
    "ready": "You're set. Use Claude Code as usual.",
    "signed_out": "Type a task to run it here. Sign in with /login for cloud and your dashboard.",
}


@pytest.fixture(autouse=True)
def saved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "tui-notifications.json"
    monkeypatch.setattr(NotificationStore, "_path", staticmethod(lambda: path))
    return path


def _status(state: str) -> ModelTuiStatus:
    signed = state != "signed_out"
    delegation: DelegationState = "hook" if state == "ready" else "off"
    models = 0 if state in ("none", "provider") else 2
    return ModelTuiStatus(
        model=QWEN if models else None,
        models=models,
        providers=1 if state == "provider" else (2 if models else 0),
        delegation=delegation,
        hooks={"prompt_hook": "installed"} if state == "ready" else {},
        signed_in=signed,
        account="sample.person@example.test" if signed else None,
    )


def _home(state: str = "ready") -> OnexTui:
    async def status() -> ModelTuiStatus:
        return _status(state)

    async def load_usage() -> Any:
        return sup.no_usage()

    return OnexTui(
        root=_root, runner=sup.Backend(), load_status=status, load_usage=load_usage
    )


# R1-01 ------------------------------------------------------------------------


def _is_yellow(colour: str | None) -> bool:
    """Yellow, amber or gold: the hue band 35 to 70 degrees, strong and light."""
    if not colour or not colour.startswith("#"):
        return False
    r, g, b = (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    hue, sat, value = colorsys.rgb_to_hsv(r, g, b)
    return 35 <= hue * 360 <= 70 and sat >= 0.45 and value >= 0.5


def test_the_yellow_detector_knows_yellow_from_the_other_roles() -> None:
    """A positive control: the detector sees the old yellow and not the rest."""
    assert _is_yellow("#fbbf24")
    assert _is_yellow("#f59e0b")
    for fine in ("#60a5fa", "#4ade80", "#f87171", "#a78bfa", "#fb923c", "#22d3ee"):
        assert not _is_yellow(fine), fine


@pytest.mark.parametrize("theme", THEMES)
def test_only_the_faster_role_is_yellow(theme: str) -> None:
    design = tui_design()
    tokens = design.theme if theme == design.theme.name else design.themes[theme]
    if tokens.dark:  # the light theme's own is a brown, drawn on white
        assert _is_yellow(Color.parse(tokens.faster).hex6.lower()), "faster: yellow"
    for name in type(tokens).model_fields:
        value = getattr(tokens, name)
        if name in ("faster", "name", "dark", "ground", "boost", "select_tint"):
            continue
        if isinstance(value, str) and value.startswith("#"):
            assert not _is_yellow(Color.parse(value).hex6.lower()), (theme, name, value)
            assert value.lower() != tokens.faster.lower(), (theme, name)


def test_an_ansi_theme_keeps_yellow_for_faster_alone() -> None:
    for name, value in _TERMINAL_TOKENS.items():
        if name == "faster":
            assert value == "ansi_yellow"
        else:
            assert value != "ansi_yellow", name


def test_the_faster_results_card_is_the_one_user_of_the_faster_role() -> None:
    welcome = tui_design().welcome
    assert list(welcome.diagram.outcome_roles) == ["success", "faster", "violet"]
    assert [s.role for s in welcome.guide.steps if s.role == "faster"] == []


PAGES = (
    ("welcome-none", "none", None),
    ("welcome-set", "models", None),
    ("welcome-on", "ready", None),
    ("config", "models", "config"),
    ("model", "models", "model"),
    ("delegation", "models", "delegation"),
    ("dashboard", "ready", "dashboard"),
    ("docker", "models", "docker"),
    ("settings", "models", "settings"),
    ("help", "models", "help"),
    ("theme", "models", "theme"),
)


def _faster_rows(lines: list[str]) -> set[int]:
    """The rows where the Faster results card, or its one-line word, may be."""
    rows: set[int] = set()
    for y, line in enumerate(lines):
        if "Faster results" in line:
            rows |= {y - 1, y, y + 1}
        if "lower cost · faster · right model" in line:
            rows.add(y)
    return rows


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize(("page", "state", "page_command"), PAGES)
async def test_no_page_draws_yellow_outside_the_faster_results_card(
    page: str, state: str, page_command: str | None, theme: str
) -> None:
    the_app = sup.app(chosen=sup.selection) if page_command else _home(state)
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot, theme)
        if page_command:
            await command(pilot, page_command)
        lines = screen_lines(the_app)
        allowed = _faster_rows(lines) if page.startswith("welcome") else set()
        stray = [
            (y, x, cell.char, cell.fg)
            for y, row in enumerate(screen_cells(the_app))
            for x, cell in enumerate(row)
            if cell.char.strip() and y not in allowed and _is_yellow(cell.fg)
        ]
        assert not stray, (page, theme, stray[:5])


async def _cells_of(
    the_app: OnexTui, words: str, theme: str, size: tuple[int, int]
) -> list[Cell]:
    async with the_app.run_test(size=size) as pilot:
        await start(pilot, theme)
        lines = screen_lines(the_app)
        y = next(i for i, line in enumerate(lines) if words in line)
        x = lines[y].index(words)
        return screen_cells(the_app)[y][x : x + len(words)]


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize(
    ("words", "size"),
    # Amended 2026-12-24 (OMN-26620 AC217): 80x24 has the big logo, so the compact
    # header is read in a lower window.
    [("no model set up", (120, 40)), ("No models set up", (80, 22))],
)
async def test_an_empty_state_line_is_the_accent_not_a_warning_yellow(
    words: str, size: tuple[int, int], theme: str
) -> None:
    cells = await _cells_of(_home("none"), words, theme, size)
    wanted = token(theme, "primary")
    assert all(same_colour(c.fg, wanted) for c in cells if c.char.strip()), [
        c.fg for c in cells
    ]
    assert not any(_is_yellow(c.fg) for c in cells)


# R1-02 ------------------------------------------------------------------------


def test_the_folder_is_the_last_name_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deep = tmp_path / "work" / "trees" / "OMN-1" / FOLDER
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)
    assert cli_tui._folder(60) == FOLDER
    assert cli_tui._folder(len(FOLDER)) == FOLDER
    assert "/" not in cli_tui._folder(60)


def test_a_name_that_does_not_fit_ends_in_an_ellipsis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deep = tmp_path / "work" / FOLDER
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)
    shown = cli_tui._folder(10)
    ellipsis = tui_design().header.ellipsis
    assert shown == FOLDER[: 10 - len(ellipsis)] + ellipsis
    assert len(shown) == 10


def test_home_reads_as_the_home_mark_and_root_as_a_slash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert cli_tui._folder(40) == tui_design().header.home
    monkeypatch.chdir("/")
    assert cli_tui._folder(40) == "/"


async def test_the_header_at_80x24_names_the_folder_and_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deep = tmp_path / "Desktop" / "worktrees" / "OMN-26620" / FOLDER
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)
    the_app = _home("models")
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        # Amended 2026-12-24 (OMN-26620 AC217): the big logo stands there until the
        # first task.
        the_app._finish_welcome()
        await sup.settle(pilot, 4)
        header = sup.text_in(the_app, the_app.query_one("#header"))
        assert FOLDER in header, header
        assert "worktrees" not in header, header
        assert "…" not in header, header
        assert "/" not in header, header


# R1-10, R1-11 -----------------------------------------------------------------


def _line(lines: list[str], words: str) -> int:
    return next(y for y, line in enumerate(lines) if words in line)


@pytest.mark.parametrize("size", [(120, 40), (120, 34), (90, 28), (80, 24)])
@pytest.mark.parametrize("state", NEXT)
async def test_every_state_shows_its_next_step_centred(
    state: str, size: tuple[int, int]
) -> None:
    said = NEXT[state]
    the_app = _home(state)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        lines = screen_lines(the_app)
        y = _line(lines, said)
        row = lines[y]
        left = len(row) - len(row.lstrip())
        right = size[0] - len(row.rstrip())
        assert abs(left - right) <= 1, (left, right, row)
        prompt = the_app.query_one("#prompt")
        assert prompt.region.bottom <= size[1]
        assert y < prompt.region.y


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("state", ["none", "models", "ready"])
async def test_the_next_step_is_in_the_foreground_with_the_command_in_the_accent(
    state: str, theme: str
) -> None:
    said = NEXT[state]
    the_app = _home(state)
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot, theme)
        lines = screen_lines(the_app)
        y = _line(lines, said)
        x = lines[y].index(said)
        cells = screen_cells(the_app)[y][x : x + len(said)]
        commands = {m.start() for m in re.finditer(r"/\w+", said)}
        spans = {
            i for m in re.finditer(r"/\w+", said) for i in range(m.start(), m.end())
        }
        for at, cell in enumerate(cells):
            if not cell.char.strip():
                continue
            wanted = token(theme, "accent" if at in spans else "foreground")
            assert same_colour(cell.fg, wanted), (at, cell, wanted)
        assert bool(commands) == (state != "ready")


async def test_the_next_step_shows_on_every_launch_not_the_first_only() -> None:
    for _ in range(3):
        the_app = _home("models")
        async with the_app.run_test(size=(120, 40)) as pilot:
            await start(pilot)
            assert NEXT["models"] in "\n".join(screen_lines(the_app))


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
async def test_signed_out_with_no_provider_is_told_to_add_one_first(
    size: tuple[int, int],
) -> None:
    """OMN-27629: signed out with nothing set up, typing a task cannot work yet,
    so the line names the first setup step, not the sign-in line."""
    bare = ModelTuiStatus(
        models=0, providers=0, delegation="off", signed_in=False, account=None
    )

    async def status() -> ModelTuiStatus:
        return bare

    async def load_usage() -> Any:
        return sup.no_usage()

    the_app = OnexTui(
        root=_root, runner=sup.Backend(), load_status=status, load_usage=load_usage
    )
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        shown = "\n".join(screen_lines(the_app))
        assert NEXT["none"] in shown, shown
        assert NEXT["signed_out"] not in shown, shown


async def test_the_next_step_follows_a_new_status_and_leaves_with_the_welcome() -> None:
    the_app = _home("none")
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        assert NEXT["none"] in "\n".join(screen_lines(the_app))
        for state in ("provider", "models", "ready"):
            the_app._show_status(_status(state))
            await settle(pilot, 3)
            shown = "\n".join(screen_lines(the_app))
            assert NEXT[state] in shown, (state, shown)
            assert not any(NEXT[o] in shown for o in NEXT if o != state), state
        the_app._finish_welcome()
        await settle(pilot, 3)
        assert NEXT["ready"] not in "\n".join(screen_lines(the_app))


async def test_nothing_is_said_before_the_status_is_read() -> None:
    the_app = _home("none")
    async with the_app.run_test(size=(120, 40)) as pilot:
        the_app._show_status(ModelTuiStatus())
        await settle(pilot, 3)
        shown = "\n".join(screen_lines(the_app))
        assert not any(NEXT[state] in shown for state in NEXT), shown


def test_the_next_step_names_only_commands_that_exist() -> None:
    design = tui_design()
    known = {path[0] for path in (s.path for s in design.shortcuts)} | {
        "config",
        "model",
        "delegation",
    }
    for words in NEXT.values():
        for name in re.findall(r"/(\w+)", words):
            assert name in known, (name, words)
        assert "/providers" not in words
        assert "/models" not in words
    assert design.words["next_none"] == NEXT["none"]
    assert design.words["next_ready"] == NEXT["ready"]
    assert design.words["next_signed_out"] == NEXT["signed_out"]
    assert len(NEXT["signed_out"]) <= 78  # one row, never cut at 80 columns


# R1-12 ------------------------------------------------------------------------


def _blank_above(lines: list[str], words: str) -> int:
    y = _line(lines, words)
    count = 0
    while y - 1 - count >= 0 and not lines[y - 1 - count].strip():
        count += 1
    return count


# Amended 2026-12-24 (OMN-26620 AC217): at 80x24 the flow has no rule of its own.
@pytest.mark.parametrize(
    "size", [(120, 40), (140, 50), (120, 34), (100, 30), (90, 28), (80, 22)]
)
@pytest.mark.parametrize("state", ["none", "ready"])
async def test_both_rules_have_the_same_blank_rows_above_them(
    state: str, size: tuple[int, int]
) -> None:
    the_app = _home(state)
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        lines = screen_lines(the_app)
        guide = _blank_above(lines, "Setup guide")
        flow = _blank_above(lines, "How it works")
        assert flow >= 1, (size, lines)
        assert flow == guide, (size, guide, flow)


# R1-21 ------------------------------------------------------------------------


def _moving_home() -> cli_tui.OnexTui:
    """The start screen whose motion does not end by itself: it stops after some seconds
    (AC200), and a busy computer needs longer than that to start."""
    the_app = _home("models")
    the_app.welcome_motion.clock = lambda: 0.0
    return the_app


async def test_a_dialog_over_the_welcome_with_motion_running_raises_nothing() -> None:
    the_app = _moving_home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        motion = the_app.welcome_motion
        assert motion.running
        the_app.push_screen(KeysScreen())
        await settle(pilot, 3)
        for _ in range(6):
            motion.advance()
            await settle(pilot, 1)
        the_app.pop_screen()
        await settle(pilot, 3)
        motion.advance()
        motion.stop()
        await settle(pilot, 2)
        assert not motion.running


@pytest.mark.parametrize(
    "gone", ["#diagram-title", "#diagram", "#guide", "#guide-title", "#guide-compact"]
)
async def test_the_motion_stops_quietly_when_a_part_is_not_mounted(gone: str) -> None:
    the_app = _moving_home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        motion = the_app.welcome_motion
        assert motion.running
        for widget in the_app.screen_stack[0].query(gone):
            await widget.remove()
        await settle(pilot, 2)
        motion.advance()
        motion.stop()
        assert not motion.running
        the_app._render_guide()
