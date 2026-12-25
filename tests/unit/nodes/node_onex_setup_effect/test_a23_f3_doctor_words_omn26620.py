# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f3 (review g7): /doctor and the Delegation tab say true, plain things.

Failure modes this catches: /doctor at 80x24 opens scrolled to the bottom, so
the "Setup check" summary and the only "! needs attention" row are above the
fold; the Delegation tab says "Now you can delegate from Claude Code." above
the line saying Claude Code still reports delegation off; the onex CLI's own
"tenant identity ... this machine ... onex local init" text reaches the page;
an optional row says "skipped" twice; the Today panel splits "Claude Code"
across two lines; customer CLI text says "this machine" or "ONEX plugin";
doctor output that cannot be read is dumped raw with an "exit N" line.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiSelection
from omnimarket.nodes.node_onex_setup_effect.doctor_page import render_doctor_page
from tests.unit.nodes.node_onex_setup_effect import dplus_support as d

pytestmark = pytest.mark.unit

_CHECKS = [
    ("Kafka/Redpanda", "unknown", "Skipped: no Kafka address set"),
    ("PostgreSQL", "unknown", "Skipped: no PostgreSQL address is set"),
    ("Python version", "healthy", "3.12"),
    ("Node.js version", "unknown", "Node.js is not installed. Fix: Install Node.js."),
    ("Dashboard", "unknown", "Not running. Start it with onex dashboard start."),
    (
        "Delegation gateway",
        "unknown",
        "Delegation gateway was not judged because no delegation identity exists on this machine yet (run: onex local init).",
    ),
    (
        "Delegation identity",
        "unhealthy",
        "No delegation tenant identity is configured on this machine. Fix: onex local init",
    ),
    (
        "Delegation local model",
        "unhealthy",
        "No model is set up, local or hosted. Fix: Run `onex` and open /config to add a provider or a Local Model.",
    ),
]
REPORT = json.dumps(
    {
        "checks": [
            {"name": n, "category": "services", "status": s, "message": m}
            for n, s, m in _CHECKS
        ]
    }
)


def _one_ready() -> ModelTuiSelection:
    return ModelTuiSelection(
        entries=(d.model_entry("m1"),), first=("openrouter", "m1"), first_url=None
    )


async def _doctor(size: tuple[int, int], raw: str, chosen=None, code: int = 0) -> str:
    replies = d.replies()
    replies[("doctor", "--json")] = raw
    replies[("doctor",)] = raw
    backend = d.Backend(by_command=replies)
    the_app = d.app(backend, chosen=chosen) if chosen else d.app(backend)
    async with the_app.run_test(size=size) as pilot:
        await d.start(pilot)
        await the_app.load_selection()
        await d.command(pilot, "doctor")
        return d.screen_text(the_app)


# Item 1: the summary and the row needing attention are on the first screen.
async def test_doctor_opens_at_the_top_at_80x24() -> None:
    shown = await _doctor((80, 24), REPORT, chosen=_one_ready)
    assert "Setup check" in shown, shown
    assert "needs attention" in shown, shown


def test_rows_needing_attention_come_before_passed_and_optional_last() -> None:
    lines = render_doctor_page(REPORT, width=100, models=[d.model_entry("m1")])
    names = [ln for ln in lines if ln.strip()]
    attention = [i for i, ln in enumerate(lines) if "! needs attention" in ln]
    passed = [i for i, ln in enumerate(lines) if "✓ ok" in ln]
    # Amended 2026-12-24 (OMN-26620 AC222): checks with nothing to say are one line at the end.
    apart = next(i for i, ln in enumerate(lines) if "more checks are for" in ln)
    assert attention, names
    assert passed, names
    assert max(attention) < min(passed) < apart, lines


# Item 3: the CLI's own words never reach the page.
def test_the_identity_row_is_plain_words() -> None:
    lines = render_doctor_page(REPORT, width=120, models=[d.model_entry("m1")])
    row = next(ln for ln in lines if "Delegation identity" in ln)
    assert "onex has no delegation identity on this computer yet." in row, row
    for bad in ("tenant", "this machine", "onex local init"):
        assert bad not in "\n".join(lines), (bad, lines)


# Item 5: "skipped" is said once, by the row's mark.
# Amended 2026-12-24 (OMN-26620 AC222): a skipped check that delegation does not need has no row.
def test_an_optional_row_does_not_say_skipped_twice() -> None:
    lines = render_doctor_page(REPORT, width=120, models=[d.model_entry("m1")])
    assert not [ln for ln in lines if "Kafka" in ln], lines
    assert "skipped" not in "\n".join(lines).lower(), lines


# Item 7: unreadable doctor output shows the plain message, not raw text or "exit N".
async def test_unreadable_doctor_output_is_a_plain_message() -> None:
    shown = await _doctor((120, 34), "Traceback (most recent call last):\nboom")
    assert "Traceback" not in shown, shown
    assert "exit 1" not in shown, shown
    assert "Could not read your setup." in shown, shown


# Item 2: while the re-read disagrees with the switch, nothing says delegation works.
async def _switch(read: str, on: bool) -> str:
    the_app = d.app(delegation=read)
    async with the_app.run_test(size=(80, 24)) as pilot:
        await d.start(pilot)
        await d.command(pilot, "delegation")
        the_app.screen.set_all(on)
        await pilot.press("ctrl+s")
        await d.settle(pilot, 12)
        # Amended 2026-12-06 (OMN-26620, screen review R1-04): the note's own
        # words too, as they wrap beside Today at 80x24.
        note = str(the_app.screen.query_one("#dnote").render())
        return " ".join((d.screen_text(the_app) + " " + note).split())


async def test_a_disagreeing_switch_does_not_say_you_can_delegate() -> None:
    shown = await _switch("off", on=True)
    # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-04)
    assert "Restart Claude Code to start using it" in shown, shown
    assert "Claude Code sends tasks" not in shown, shown


async def test_an_open_tab_that_is_on_still_says_you_can_delegate() -> None:
    the_app = d.app(delegation="hook")
    async with the_app.run_test(size=(120, 34)) as pilot:
        await d.start(pilot)
        await d.command(pilot, "delegation")
        shown = " ".join(d.screen_text(the_app).split())
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
    assert "Claude Code sends tasks" in shown, shown


# Item 6: "Claude Code" is never split across two lines in the Today panel.
@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 34)])
async def test_today_panel_never_splits_claude_code(size: tuple[int, int]) -> None:
    the_app = d.app()
    async with the_app.run_test(size=size) as pilot:
        await d.start(pilot)
        await d.command(pilot, "delegation")
        lines = d.screen_lines(the_app)
    for at, line in enumerate(lines):
        cell = line.split("│")
        if len(cell) >= 4 and cell[-2].rstrip().endswith("back to Claude"):
            raise AssertionError((at, line))
        if len(cell) >= 4 and cell[-2].strip() == "Code":
            raise AssertionError((at, line))


# Item 4: customer CLI strings use "this computer" and "onex plugin".
_NODE = Path(cli_tui.__file__).parent
_ROOT = Path(cli_tui.__file__).parents[2]
_FILES = [
    _ROOT / "handlers/routing/customer_key_terminus.py",
    _NODE / "cli.py",
    _NODE / "cli_plugins.py",
    _NODE / "handlers/handler_setup_claude.py",
    _NODE / "handlers/handler_onex_setup.py",
    _NODE / "handlers/handler_setup_environment.py",
]
_WRONG = ("this machine", "ONEX plugin", "ONEX profile", "ONEX workspace", "for ONEX")


def _text_literals(path: Path) -> list[str]:
    """String literals that are not docstrings."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(
                node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
        ):
            skip.add(id(node.body[0].value))
    return [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and id(n) not in skip
    ]


def test_customer_cli_strings_use_one_name() -> None:
    found = [
        (path.name, text)
        for path in _FILES
        for text in _text_literals(path)
        for wrong in _WRONG
        if wrong in text
    ]
    assert found == [], found
