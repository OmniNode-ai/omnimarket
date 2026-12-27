# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 independent screen review 2026-12-06 (builder f31): /help, the
icons, Settings, /docker's last start, unknown commands and /doctor.

Failure modes:
  R07a  /help opens scrolled: /config and the intro sentence are off the top.
  R07b  a compact window keeps the welcome's state lines above /help, which the
        status bar already says.
  R07c  the output's scrollbar is a wide block, or shows when nothing scrolls.
  R08a  a command with a tab uses another icon than its tab.
  R08b  one icon names two different things.
  R16a  Settings' values do not start in one column inside a panel.
  R16b  a value is split from its label onto a second line.
  R16c  the theme shows its internal name ("onex-dark").
  R17a  the last start prints docker's own lines.
  R17b  the start lines are not aligned (a leading space survives).
  R17c  an unknown service has no plain name.
  R17d  a failure on the Docker page uses another mark than the other pages.
  R19a  an unknown command answers one of two different sentences.
  R19b  /models or /providers is suggested.
  R20a  doctor check names mix styles.
  R20b  "0 skipped" is printed.
  R20c  the fix line is lower case, or not a sentence.
"""

from __future__ import annotations

import json
import re

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OutputPane
from omnimarket.nodes.node_onex_setup_effect.doctor_page import render_doctor_page
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    panels,
    replies,
    screen_lines,
    screen_text,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_SIZES = [(80, 24), (120, 40)]


# --- R1-07: /help ----------------------------------------------------------


@pytest.mark.parametrize("size", _SIZES)
async def test_help_opens_at_its_top(size: tuple[int, int]) -> None:
    """R07a."""
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "help")
        lines = screen_lines(made)
    shown = "\n".join(lines)
    assert "Type a task and press enter" in shown, shown
    config = next(i for i, line in enumerate(lines) if "/config" in line)
    model = next(i for i, line in enumerate(lines) if "/model" in line)
    assert config < model, shown


async def test_compact_help_does_not_repeat_the_state_lines() -> None:
    """R07b."""
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "help")
        shown = screen_text(made)
    assert "models saved" not in shown, shown
    assert "is tried first" not in shown, shown


async def test_output_scrollbar_is_slim_and_only_when_it_scrolls() -> None:
    """R07c."""
    for size, scrolls in (((80, 24), True), ((120, 40), False)):
        made = app()
        async with made.run_test(size=size) as pilot:
            await start(pilot)
            await command(pilot, "help")
            pane = made.query_one("#output", OutputPane)
            assert pane.show_vertical_scrollbar is scrolls, size
            assert pane.scrollbar_size_vertical == (1 if scrolls else 0), size


# --- R1-08: one icon per thing ------------------------------------------------

_THING = re.compile(r"^(nav|cmd|step|flow)_(.+)$")


def _glyph_things(field: str, *, tabs_only: bool) -> dict[str, set[str]]:
    """icon -> the things that wear it (a tab, card and command of one thing
    are one thing)."""
    found: dict[str, set[str]] = {}
    for name, spec in tui_design().icons.glyphs.items():
        match = _THING.match(name)
        if tabs_only and not match:
            continue
        thing = match.group(2) if match else name
        found.setdefault(getattr(spec, field), set()).add(thing)
    return found


@pytest.mark.parametrize("field", ["fallback", "nerd", "ascii"])
def test_a_command_wears_its_tabs_icon(field: str) -> None:
    """R08a."""
    glyphs = tui_design().icons.glyphs
    for thing in ("config", "model", "delegation", "dashboard", "docker", "settings"):
        wanted = getattr(glyphs[f"nav_{thing}"], field)
        assert getattr(glyphs[f"cmd_{thing}"], field) == wanted, thing
    for thing in ("config", "model", "delegation"):
        assert getattr(glyphs[f"step_{thing}"], field) == getattr(
            glyphs[f"nav_{thing}"], field
        ), thing


def test_the_tab_icons_are_the_agreed_ones() -> None:
    """R08a, the source: ≡ config, ⬡ model, ━● delegation, ▦ dashboard, ◫ docker."""
    glyphs = tui_design().icons.glyphs
    agreed = {
        "config": "≡",
        "model": "⬡",
        "delegation": "━●",
        "dashboard": "▦",
        "docker": "◫",
    }
    for thing, shown in agreed.items():
        assert glyphs[f"cmd_{thing}"].fallback == shown, thing


@pytest.mark.parametrize("field", ["fallback", "nerd", "ascii"])
def test_no_icon_names_two_things(field: str) -> None:
    """R08b: across tabs, cards and commands in every mode, and across every
    icon in the plain mode."""
    for icon, things in _glyph_things(field, tabs_only=True).items():
        assert len(things) == 1, (icon, things)
    if field == "fallback":
        for icon, things in _glyph_things(field, tabs_only=False).items():
            assert len(things) == 1, (icon, things)


@pytest.mark.parametrize("size", _SIZES)
async def test_help_and_palette_rows_use_the_tabs_icons(size: tuple[int, int]) -> None:
    """R08a on the screen: /model shows ⬡ in /help, /docker shows ◫."""
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "help")
        shown = screen_text(made)
    for icon, name in (("⬡", "/model"), ("◫", "/docker"), ("━●", "/delegation")):
        assert re.search(rf"{re.escape(icon)}\s+{name}\b", shown), (name, shown)


# --- R1-16: Settings ------------------------------------------------------------

_ROW = re.compile(r"^\s*(Theme|Notifications|Motion|Dashboard|Environment)(\s+)(\S.*)$")


async def _settings(size: tuple[int, int], theme: str = "onex-dark"):
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot, theme)
        await command(pilot, "settings")
        await settle(pilot, 12)
        shown = panels(made)
        return {
            title: "\n".join(
                line.lstrip("│ ").rstrip("│ ")
                for line in text_in(made, widget).splitlines()
            )
            for title, widget in shown.items()
        }


@pytest.mark.parametrize("size", _SIZES)
async def test_settings_values_line_up_in_one_column(size: tuple[int, int]) -> None:
    """R16a, R16b."""
    both = await _settings(size)
    for title in ("Account", "Look"):
        rows = [m for m in map(_ROW.match, both[title].splitlines()) if m]
        assert rows, both[title]
        assert len({m.start(3) for m in rows}) == 1, both[title]
    look = [_ROW.match(r) for r in both["Look"].splitlines()]
    assert {m.group(1) for m in look if m} == {"Theme", "Notifications", "Motion"}
    # The dashboard address starts on its label's row, not under it.
    # Amended 2026-12-06 (OMN-26620, integration: orchestrator decision 2026-12-06: one value column in every panel and no value cut, so at 80x24 a long address wraps inside its own column)
    account = both["Account"].splitlines()
    at = next(
        i
        for i, line in enumerate(account)
        if (m := _ROW.match(line)) and m.group(1) == "Dashboard"
    )
    row = _ROW.match(account[at])
    assert row, both["Account"]
    assert row.group(3).startswith("dashboard.example"), both["Account"]
    # A wrapped address goes on in the lines under it, up to the next blank one.
    rest = []
    for line in account[at + 1 :]:
        if not line.strip() or _ROW.match(line):
            break
        rest.append(line.strip())
    whole = row.group(3).strip() + "".join(rest)
    assert whole.startswith("dashboard.example.test"), both["Account"]


@pytest.mark.parametrize(
    ("theme", "plain"), [("onex-dark", "Dark"), ("onex-light", "Light")]
)
async def test_settings_shows_the_theme_by_its_plain_name(
    theme: str, plain: str
) -> None:
    """R16c."""
    both = await _settings((120, 40), theme)
    theme_row = next(
        m
        for m in map(_ROW.match, both["Look"].splitlines())
        if m and m.group(1) == "Theme"
    )
    assert theme_row.group(3).strip() == plain, both["Look"]
    assert "onex-" not in both["Look"], both["Look"]


def test_theme_names_in_plain_words() -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_theme import theme_label

    assert theme_label("onex-dark") == "Dark"
    assert theme_label("onex-light") == "Light"
    assert theme_label("nord") == "Nord"
    assert theme_label("solarized-light") == "Solarized light"
    assert theme_label("ansi-dark") == "Terminal dark"


# --- R1-17: /docker ----------------------------------------------------------------

_STACK = {
    "stack": [
        {"name": "postgres", "state": "running"},
        {"name": "redpanda", "state": "running"},
    ]
}
_RAW = (
    "Network onex-self-hosted_default Created\n"
    "Container onex-self-hosted-postgres-1 Running\n"
    " Container onex-self-hosted-redpanda-1 Running\n"
    " Container onex-self-hosted-cache-1 Started\n"
)


def test_start_lines_are_plain_and_aligned() -> None:
    """R17a, R17b, R17c."""
    from omnimarket.nodes.node_onex_setup_effect.cli_stack import plain_start_lines

    lines = plain_start_lines(_RAW)
    assert [line.split() for line in lines] == [
        ["Database", "running"],
        # Amended 2026-12-24 (OMN-26620 AC223): "Event bus" says little to a new user.
        ["Message", "server", "running"],
        ["Cache", "started"],
    ], lines
    assert (
        len(
            {
                line.index("running" if "running" in line else "started")
                for line in lines
            }
        )
        == 1
    ), lines
    assert not any(line.startswith(" ") for line in lines), lines
    assert "Container" not in " ".join(lines)


def test_a_plain_note_is_kept_as_it_is() -> None:
    """R17a, the control: the stack's own sentence is not a docker line."""
    from omnimarket.nodes.node_onex_setup_effect.cli_stack import plain_start_lines

    assert plain_start_lines("The stack is starting.") == ["The stack is starting."]


async def test_the_page_shows_the_plain_start_lines() -> None:
    """R17a on the screen."""
    made = app(
        Backend(by_command={**replies(), ("stack", "status"): json.dumps(_STACK)})
    )
    made.docker_log = _RAW
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 12)
        stack = text_in(made, panels(made)["Self-hosted stack"])
    assert "Container" not in stack, stack
    assert "onex-self-hosted" not in stack, stack
    assert re.search(r"Database\s+running", stack), stack


def test_docker_failures_use_the_pages_failure_mark() -> None:
    """R17d: ✗, as Providers, Models and Delegation draw it."""
    words = tui_design().words
    failed = tui_design().glyphs.failed
    for key in (
        "docker_problem",
        "docker_impaired",
        "docker_unhealthy",
        "docker_paused",
    ):
        assert words[key].startswith(failed), (key, words[key])


# --- R1-19: unknown commands ----------------------------------------------------------


# Amended 2026-12-06 (OMN-26620, integration: orchestrator decision 2026-12-06: a real onex CLI command typed in the TUI is sent to the terminal with its full words; /models is one, covered by test_f35_integration_fixes_omn26620)
@pytest.mark.parametrize("typed", ["providers", "nosuchthing"])
async def test_every_unknown_command_gets_one_sentence(typed: str) -> None:
    """R19a, R19b."""
    made = app()
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await command(pilot, typed)
        shown = screen_text(made)
    assert f"No command called /{typed}. Type / to see the list." in shown, shown
    assert "onex CLI command" not in shown, shown
    assert "no onex command matches" not in shown, shown
    assert "Did you mean" not in shown, shown


async def test_the_palette_never_lists_models_or_providers() -> None:
    """R19b."""
    made = app()
    async with made.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await command(pilot, "help")
        shown = screen_text(made)
    assert not re.search(r"/(models|providers)\b", shown), shown


# --- R1-20: /doctor ------------------------------------------------------------------------


def _doctor(checks: list[dict[str, str]], width: int = 120) -> list[str]:
    return render_doctor_page(json.dumps({"checks": checks}), width=width)


_CHECKS = [
    {"name": "local-model", "status": "unhealthy", "message": "no answer"},
    {"name": "python", "status": "healthy", "message": "version 3.12"},
    {"name": "sign-in", "status": "healthy", "message": "signed in"},
    {"name": "Local Model", "status": "healthy", "message": "Ready"},
    {"name": "OpenRouter", "status": "healthy", "message": "Ready"},
]


def test_doctor_names_share_one_style() -> None:
    """R20a."""
    rows = _doctor(_CHECKS)[1:]
    names = []
    for row in rows:
        match = re.match(
            r"^(?:! needs attention|✓ ok|\u2013 skipped)\s+(.+?)\s{2,}", row
        )
        assert match, row
        names.append(match.group(1))
    assert names == ["Local model", "Python", "Sign-in", "Local model", "OpenRouter"], (
        names
    )


def test_doctor_does_not_print_a_zero_skipped() -> None:
    """R20b, with its control: a real skip is still counted."""
    assert "skipped" not in _doctor(_CHECKS)[0], _doctor(_CHECKS)[0]
    skipped = [*_CHECKS, {"name": "other", "status": "unknown", "message": "x"}]
    assert "1 skipped" in _doctor(skipped)[0], _doctor(skipped)[0]


def test_doctor_fix_line_reads_as_a_sentence() -> None:
    """R20c."""
    row = next(r for r in _doctor(_CHECKS) if "Local model" in r and "no answer" in r)
    assert "Fix: run onex update, then /doctor again." in row, row
    assert "fix:" not in row, row
