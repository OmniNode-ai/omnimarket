# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""
Criterion: AC8 (OMN-26620 review, 2026-11-27): the literal scan sees glyphs and display words, and the TUI's pages hold none.

Failure modes:
- LS1: a glyph (any non-ASCII character) written in code passes the scan
- LS2: a lowercase word handed straight to the screen (Text, append, update) passes the scan
- LS3: the scan flags a docstring, a log line or a whitespace character, so it cannot be kept green honestly
- LS4: cli_tui.py, doctor_page.py or metering_page.py still holds such a literal

Added 2026-12-28, after a review found signs in six files that nobody scanned:
- LS5: a file of the onex TUI or of a setup command, a new one too, is not read by the scan
- LS6: one of the 17 customer command modules writes a sign (a non-ASCII character or a colour) in code
- LS7: the list of names that are not shown hides a sign, a second use of a name, or keeps
  a name that is gone
- LS8: the help of a command, which is its docstring, holds a sign: the scan leaves docstrings out
- LS9: a colour is written as a terminal's colour name ("red") instead of a role of the theme
What the moved signs draw is in test_moved_signs_omn26620.py.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.cli.test_cli_failure_static_omn26620_a25 import COMMAND_MODULES
from tests.unit.nodes.node_onex_setup_effect import tui_parts

pytestmark = pytest.mark.unit

_NODE: Path = Path(cli_tui.__file__).parent

_CLEAN: str = '''
def shown(text, n):
    """A docstring may say ✓ and words."""
    _LOG.warning("a log line may say words")
    gap = "\\u00a0"
    return text.append(f"{n}")
'''


@pytest.mark.parametrize(
    ("planted", "found"),
    [
        ("_X = '◆'\n", "◆"),
        ("_Y = Text('planted words')\n", "planted words"),
        ("_Z = line.append(f'{count} planted')\n", " planted"),
        ("_W = box.update('planted')\n", "planted"),
        ("_V = Text((f'{n} planted', 'x'))\n", " planted"),
    ],
)
def test_the_scan_catches_a_planted_glyph_or_display_word(
    planted: str, found: str
) -> None:
    """LS1, LS2: each planted literal is reported (the positive controls)."""
    assert found in cli_tui.literal_scan(_CLEAN + planted)


def test_the_scan_passes_docstrings_logs_and_spaces() -> None:
    """LS3."""
    assert cli_tui.literal_scan(_CLEAN) == []


#: Names the scan takes for words, and nobody sees, each as often as it stands there: settings
#: of the terminal or the shell, the name of a constant, and the names two switches are stored under.
_NOT_SHOWN: dict[str, Counter[str]] = {
    "cli_feedback.py": Counter({"desktop": 1, "motion": 1}),
    "cli_state_names.py": Counter({"PROGRAM": 1}),
    "cli_theme.py": Counter({"COLORTERM": 2}),
    "setup_shell_profiles.py": Counter({"ZDOTDIR": 1}),
}
_COLOURS = frozenset(
    [
        "black",
        "red",
        "green",
        "yellow",
        "blue",
        "magenta",
        "cyan",
        "white",
        "grey",
        "gray",
        "orange",
        "purple",
    ]
)
_STYLES = _COLOURS | frozenset(
    ["bold", "dim", "italic", "underline", "reverse", "not", "on"]
)
#: The colour behind everything in onex's own theme file, a key of the theme's model.
_GROUND = {"cli_theme.py": ["black"]}
_ALL = sorted({*_NODE.glob("*.py"), *COMMAND_MODULES})


def _name(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"


def _files() -> list[str]:
    """Every file at the top of the setup node: the pages, the tables, the commands."""
    return sorted(path.name for path in _NODE.glob("*.py"))


def _written(name: str, source: str) -> list[str]:
    """What ``source`` writes that a person can see."""
    found = Counter(cli_tui.literal_scan(source))
    return sorted((found - _NOT_SHOWN.get(name, Counter())).elements())


def _help(source: str) -> list[str]:
    """The docstrings that onex prints as the help of a command."""
    return [
        ast.get_docstring(node) or ""
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(
            isinstance(mark, ast.Call)
            and isinstance(mark.func, ast.Attribute)
            and mark.func.attr in {"command", "group"}
            for mark in node.decorator_list
        )
    ]


def _signs(source: str) -> list[str]:
    """The colours and the texts with a sign among what the scan finds, and in the help."""
    found = [*cli_tui.literal_scan(source), *_help(source)]
    return [text for text in found if not text.isascii() or text.startswith("#")]


def _colour_names(source: str) -> list[str]:
    """The styles written with a colour of the terminal: "red", "bold bright_cyan"."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            words = {word.removeprefix("bright_") for word in node.value.split()}
            if words & _COLOURS and words <= _STYLES:
                found.append(node.value)
    return found


@pytest.mark.parametrize("name", _files())
def test_a_file_of_the_setup_node_writes_no_literal(name: str) -> None:
    """LS4, LS5, LS7."""
    assert _written(name, (_NODE / name).read_text(encoding="utf-8")) == []


def test_every_part_of_the_tui_and_every_setup_command_is_read() -> None:
    """LS5: the files the spec names are among those the test above reads."""
    named = {path.name for path in tui_parts.FILES}
    named |= {path.name for path in COMMAND_MODULES if path.parent == _NODE}
    named |= {"cli_model_table.py", "doctor_page.py", "metering_page.py"}
    assert named <= set(_files())


@pytest.mark.parametrize("module", COMMAND_MODULES, ids=_name)
def test_a_customer_command_writes_no_sign(module: Path) -> None:
    """LS6, LS8."""
    assert _signs(module.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("path", _ALL, ids=_name)
def test_no_colour_is_a_name_of_the_terminal(path: Path) -> None:
    """LS9."""
    found = _colour_names(path.read_text(encoding="utf-8"))
    assert found == _GROUND.get(path.name, [])


@pytest.mark.parametrize("planted", ["_X = '●'", "_X = ('a b', '#a1b2c3')"])
def test_a_planted_sign_is_found_in_every_file(planted: str) -> None:
    """LS5, LS6, LS7: the control, in each file with its own list of names."""
    for name in _files():
        source = (_NODE / name).read_text(encoding="utf-8")
        assert len(_written(name, f"{source}\n{planted}\n")) == 1, name
    for module in COMMAND_MODULES:
        source = module.read_text(encoding="utf-8")
        assert len(_signs(f"{source}\n{planted}\n")) == 1, module


def test_a_planted_help_a_colour_name_and_a_second_use_are_found() -> None:
    """LS7, LS8, LS9: the controls."""
    command = (
        '@group.command("x")\ndef x() -> None:\n    """One thing — and another."""\n'
    )
    assert len(_signs(command)) == 1
    assert _signs(command.replace("—", "and")) == []
    for style in ("red", "bold bright_cyan", "white on blue"):
        assert _colour_names(f"_X = {style!r}\n") == [style]
    source = (_NODE / "cli_feedback.py").read_text(encoding="utf-8")
    assert _written("cli_feedback.py", f'{source}\nText("motion")\n') == ["motion"]


def test_the_names_nobody_sees_are_still_there_and_hold_no_sign() -> None:
    """LS7."""
    for name, unseen in _NOT_SHOWN.items():
        source = (_NODE / name).read_text(encoding="utf-8")
        assert unseen <= Counter(cli_tui.literal_scan(source)), name
        assert all(word.isascii() and word.isalpha() for word in unseen), name
