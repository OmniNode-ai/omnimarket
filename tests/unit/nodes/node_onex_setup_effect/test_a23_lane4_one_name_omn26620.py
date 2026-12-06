# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 29 (AC141): one name for each thing.

Failure modes this catches, over every customer string in tui_design.yaml: the
plugin is "the ONEX plugin" in one place and "the onex plugin" in another; "this
machine" beside "this computer"; "Claude" for what is Claude Code elsewhere; the
answer card says "Delegation Complete" and "Run: run-5f3a"; the home footer says
"? help" for the window every page calls "? keys"; the keys window says tab is
"next page" everywhere, but at the prompt tab completes a command.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from rich.console import Console

from omnimarket.nodes.node_onex_setup_effect import cli_tui

pytestmark = pytest.mark.unit

_YAML = Path(cli_tui.__file__).with_name("tui_design.yaml")


def _strings(node: object, where: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(node, str):
        yield where, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(value, f"{where}.{key}")
    elif isinstance(node, list):
        for at, value in enumerate(node):
            yield from _strings(value, f"{where}[{at}]")


_ONE_NAME = {
    "the onex plugin": re.compile(r"ONEX plugin"),
    "this computer": re.compile(r"this machine"),
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 6): "Claude Code" may be
    # joined by a no-break space so the Today panel never splits it.
    "Claude Code": re.compile(r"\bClaude\b(?![ \u00a0]Code)"),
    "Done": re.compile(r"Delegation Complete"),
    "run <id>": re.compile(r"\bRun: "),
}


def test_each_thing_has_one_name_in_the_words_file() -> None:
    design = yaml.safe_load(_YAML.read_text(encoding="utf-8"))
    found = [
        (name, where, text)
        for where, text in _strings(design)
        for name, wrong in _ONE_NAME.items()
        if wrong.search(text)
    ]
    assert found == [], found


def test_the_home_footer_calls_the_window_keys() -> None:
    design = yaml.safe_load(_YAML.read_text(encoding="utf-8"))
    main = design["footer"]["screens"]["main"]["keys"]
    assert {"label": "?", "words": "keys"} in main, main


def test_the_keys_window_says_what_tab_does_at_the_prompt() -> None:
    design = yaml.safe_load(_YAML.read_text(encoding="utf-8"))
    # Amended 2026-12-06 (OMN-26620 Amendment 23, fixer f12): f4 (item 35, one
    # window) moved the prompt's tab into the Prompt group, shown first on the
    # main page; Everywhere's tab is "next page" alone.
    prompt = next(g for g in design["keys"] if g["title"] == "Prompt")
    assert prompt["page"] == "main", prompt
    tab = dict(prompt["rows"])["tab"]
    assert "complete" in tab, tab
    assert "tab complete" in design["words"]["help_keys"]


def test_an_unknown_cost_is_a_dash() -> None:
    design = yaml.safe_load(_YAML.read_text(encoding="utf-8"))
    assert design["words"]["delegation_cost_unknown"] == "-"


def test_the_answer_card_says_done_and_the_run_plainly() -> None:
    out = io.StringIO()
    record = {
        "model": "m",
        "tokens_in": 1,
        "tokens_out": 1,
        "seconds": 0.5,
        "cost": 0.0,
    }
    Console(file=out, width=100, color_system=None).print(
        cli_tui.RunCard(record, 0.0, "run-5f3a")
    )
    shown = out.getvalue()
    assert "✓ Done" in shown, shown
    assert "run 5f3a" in shown, shown
    assert "run-5f3a" not in shown, shown
    assert "Delegation Complete" not in shown, shown
