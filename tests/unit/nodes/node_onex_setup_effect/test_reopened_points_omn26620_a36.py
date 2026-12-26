# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What an independent review of 26 December found open in the onex TUI (OMN-26620).

Failure modes, from that review:
R1 (AC2)   At 80x24 the empty prompt's words are cut: "@ fo", or "or type" in an empty project.
R2 (AC10)  A colour is written in the code by its name ("red", "bold red") and not by its role.
R3 (AC11)  The signs of the running line are written in the code, so the design changes nothing.
R4 (AC12)  "every command" is promised somewhere that no test opens, such as /help.
R5 (AC164) Docker's own text stands in another field of --json than the log.
R6 (AC236) /update does not say that another onex starts when onex is typed.
"""

from __future__ import annotations

import ast
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from rich.cells import cell_len
from rich.color import ANSI_COLOR_NAMES
from textual.widgets import Input

from omnimarket.handlers.update_record import keep
from omnimarket.nodes.node_onex_setup_effect import cli_tui, tui_base
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard import onex_root
from omnimarket.nodes.node_onex_setup_effect.models import model_tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.tui_update import QuietLoad
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    QWEN,
    Backend,
    app,
    command,
    offline,
    one,
    replies,
    screen_lines,
    screen_text,
    settle,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_stack_gaps_omn26620_a24 import (
    DOCKER_TEXT,
    LEAKS,
    NEXT_STEPS,
    FakeCompose,
    _invoke,
    compose,
    engine,
)
from tests.unit.nodes.node_onex_setup_effect.update_stand_in import (
    NEW,
    OLD,
    Updater,
    updater,
)

__all__ = ["compose", "engine", "offline", "updater"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_NODE = Path(cli_tui.__file__).parent
_SOURCES = sorted(
    {
        *_NODE.glob("*.py"),
        *(_NODE.parent / "node_onex_update_effect").glob("*.py"),
        *(_NODE.parent / "node_onex_sign_in_effect").glob("*.py"),
        # "rules_*" belong to the team's own tools, not to onex.
        *(_NODE.parent.parent / "handlers").glob("[!r]*.py"),
        *(_NODE.parent.parent / "handlers").glob("r[!u]*.py"),
        *(_NODE.parent / "node_model_setup_effect").rglob("*.py"),
    }
)


_ROOT = _NODE.parent.parent
#: Files outside the TUI whose words a customer of onex reads.
_CUSTOMER_TEXT = sorted(
    {
        *(_ROOT / "nodes/node_onex_installer_render_compute").rglob("*.py"),
        *(_ROOT / "nodes/node_onex_sign_in_effect").rglob("*.py"),
        *(_ROOT / "nodes/node_onex_update_effect").rglob("*.py"),
        *(_ROOT / "handlers").glob("*.py"),
        *(_ROOT / "cli").glob("*.py"),
    }
)


# R1 -------------------------------------------------------------------------


@pytest.mark.parametrize("window", [(80, 24), (100, 30), (140, 40)])
@pytest.mark.parametrize(
    "file",
    ["", "main.py", "a_rather_long_name_of_a_module.py", "a_long_name_" * 7 + "x.py"],
)
async def test_ac2_the_words_of_the_empty_prompt_are_never_cut(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, window: tuple[int, int], file: str
) -> None:
    if file:
        (tmp_path / file).write_text("print('hello')\n" * 20)
    monkeypatch.chdir(tmp_path)
    made = app()
    async with made.run_test(size=window) as pilot:
        await start(pilot)
        prompt = one(made, "#prompt")
        assert isinstance(prompt, Input)
        assert await until(pilot, lambda: "“" in prompt.placeholder), prompt.placeholder
        await settle(pilot, 6)
        for size in (window, (80, 24)):
            await pilot.resize_terminal(*size)
            await settle(pilot, 6)
            said = prompt.placeholder
            assert "press ↓" in said
            assert cell_len(said) < prompt.content_size.width, said
            assert said in screen_text(made), screen_text(made)
    assert "files" in said or file != "main.py", "too much was left out"


async def test_ac2_after_an_answer_a_new_window_size_brings_no_example_back() -> None:
    answer = {"response": "Yes.", "model_name": QWEN, "provider": "127.0.0.1:11434"}
    said = json.dumps({"status": "success", "result": answer})
    made = app(Backend(by_command={**replies(), ("delegate",): said}))
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        prompt = one(made, "#prompt")
        assert isinstance(prompt, Input)
        assert await until(pilot, lambda: "“" in prompt.placeholder)
        await pilot.press(*"hello", "enter")
        after = tui_design().prompt_follow_up
        assert await until(pilot, lambda: prompt.placeholder == after)
        await pilot.resize_terminal(80, 24)
        await settle(pilot, 6)
        assert prompt.placeholder == after


@pytest.mark.parametrize("window", [(80, 24), (140, 40)])
async def test_ac2_the_end_of_a_long_task_is_on_the_screen(
    window: tuple[int, int],
) -> None:
    """The prompt stood two cells over the right edge, and what was typed last with it."""
    made = app()
    async with made.run_test(size=window) as pilot:
        await start(pilot)
        prompt = one(made, "#prompt")
        assert isinstance(prompt, Input)
        prompt.focus()
        prompt.value = "x" * 200
        await settle(pilot, 4)
        await pilot.press("end", *"abcdef")
        await settle(pilot, 6)
        assert "xabcdef" in screen_text(made), screen_text(made)


# R2 -------------------------------------------------------------------------

_LOOKS = {
    "bold",
    "dim",
    "italic",
    "underline",
    "reverse",
    "strike",
    "blink",
    "not",
    "on",
}
#: The names of colours, less those that are the names of roles.
_COLOURS = {name.replace("_", " ") for name in ANSI_COLOR_NAMES} | set(ANSI_COLOR_NAMES)
_COLOURS -= {"default", *type(tui_design().theme).model_fields}
_CSS_COLOUR = re.compile(r"(?:color|background|border[\w-]*|tint)\s*:\s*([^;}\n]+)")


def _named_colours(text: str) -> list[str]:
    words = [word.removeprefix("ansi_") for word in text.lower().split()]
    return [word for word in words if word in _COLOURS]


def _explaining(tree: ast.AST) -> set[int]:
    """The docstrings: text that only explains the code."""
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }


def _colours_in(source: str) -> list[str]:
    """Every string or triple of numbers of the code that gives a colour."""
    found = []
    tree = ast.parse(source)
    #: "black" is also one of the three kinds of ground: a mode, and no colour.
    modes = {
        id(value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values, strict=True)
        if isinstance(key, ast.Constant) and key.value == "ground"
    }
    explains = _explaining(tree)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.keyword)
            and node.arg in ("fg", "bg", "color")
            and isinstance(node.value, ast.Tuple)
        ):
            found.append(ast.unparse(node.value))
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in modes | explains:
            continue
        words = node.value.lower().split()
        named = _named_colours(node.value)
        if len(named) and len(named) + sum(word in _LOOKS for word in words) == len(
            words
        ):
            found.append(node.value)
        found += re.findall(r"#[0-9a-fA-F]{6}\b|\brgb\(\s*\d+", node.value)
        for value in _CSS_COLOUR.findall(node.value):
            found += _named_colours(value)
    return found


@pytest.mark.parametrize(
    "planted",
    [
        'Text("x", style="red")',
        'Text.assemble(("x", "bold red"))',
        'line.stylize("on bright_blue")',
        'CSS = "Box { border: round yellow; }"',
        'CSS = "Box { color: #ff0000; }"',
        'CSS = "Box { color: ansi_red; }"',
        'click.style("x", fg=(96, 165, 250))',
    ],
)
def test_ac10_the_look_finds_a_planted_colour(planted: str) -> None:
    """The control: a colour in the code is seen."""
    assert _colours_in(planted)


@pytest.mark.parametrize("path", _SOURCES, ids=lambda path: path.name)
def test_ac10_no_code_names_a_colour(path: Path) -> None:
    assert _colours_in(path.read_text(encoding="utf-8")) == []


def test_ac10_the_dark_theme_is_black() -> None:
    theme = tui_design().theme
    assert (theme.background.lower(), theme.panel.lower()) == ("#000000", "#0a0a0a")


# R3 -------------------------------------------------------------------------


@pytest.mark.parametrize("drawn", [True, False])
def test_ac11_the_running_signs_are_those_of_the_design(
    monkeypatch: pytest.MonkeyPatch, drawn: bool
) -> None:
    spinner = tui_design().spinner.model_copy(
        update={"frames": tuple("abcd"), "fallback_frames": tuple("wxyz")}
    )
    changed = tui_design().model_copy(update={"spinner": spinner})
    for place in (tui_base, model_tui_design):
        monkeypatch.setattr(place, "tui_design", lambda: changed)
    monkeypatch.setattr(tui_base, "_braille_supported", lambda: drawn)
    assert tui_base._spinner_frames() == tuple("abcd" if drawn else "wxyz")


def test_ac11_nothing_takes_the_signs_past_the_fallback() -> None:
    """One place chooses them: a page that reads the frames itself never falls back."""
    readers = [
        path.name
        for path in _NODE.glob("*.py")
        if re.search(r"spinner\s*\.\s*frames", path.read_text(encoding="utf-8"))
    ]
    assert readers == ["tui_base.py"]


# R4 -------------------------------------------------------------------------


def _said_in(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for one_value in value.values():
            yield from _said_in(one_value)
    elif isinstance(value, list):
        for one_value in value:
            yield from _said_in(one_value)


def _promises(texts: Iterator[str]) -> list[str]:
    return [text for text in texts if "every command" in " ".join(text.split()).lower()]


def _texts_of_code(path: Path) -> Iterator[str]:
    """All text of the code but what only explains it."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    explains = _explaining(tree)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in explains
        ):
            yield node.value


def test_ac12_no_text_of_the_tui_promises_every_command() -> None:
    assert _promises(iter(["Here is\n  Every  command."]))  # the control
    for data in sorted(_NODE.glob("*.yaml")):
        assert _promises(_said_in(yaml.safe_load(data.read_text()))) == [], data.name
    for path in _NODE.glob("*.py"):
        assert _promises(_texts_of_code(path)) == [], path.name


@pytest.mark.parametrize("path", _CUSTOMER_TEXT, ids=lambda path: path.name)
def test_ac12_no_other_text_of_onex_promises_it(path: Path) -> None:
    """Also the help of the installer and of the commands."""
    assert _promises(_texts_of_code(path)) == []


# R5 -------------------------------------------------------------------------

_RAW = (1, DOCKER_TEXT, DOCKER_TEXT)


@pytest.mark.parametrize(
    ("args", "failing", "output"),
    [
        (args, failing, output)
        for args, failing in (
            (["start"], "up"),
            (["stop"], "down"),
            (["restart"], "restart"),
            (["reset", "--yes"], "down"),
        )
        for output in ("--json", "")
    ]
    + [(["logs", "database"], "logs", "")],  # it has no --json
)
def test_ac164_dockers_text_stands_in_the_log_field_only(
    compose: FakeCompose,
    engine: list[list[str]],
    args: list[str],
    failing: str,
    output: str,
) -> None:
    compose.answers[f" {failing}"] = _RAW
    result = _invoke([*args, *([output] if output else [])])
    assert any(f" {failing}" in " ".join(call) for call in compose.calls), "not run"
    if output:
        said = json.loads(result.output)
        shown = json.dumps(
            {name: value for name, value in said.items() if name != "log"}
        )
        note = str(said.get("note") or said.get("problem") or "")
    else:
        shown = note = result.output
    assert not [leak for leak in LEAKS if leak in shown], shown
    assert any(step in note.lower() for step in NEXT_STEPS), note


# R6 -------------------------------------------------------------------------


@pytest.mark.parametrize("window", [(60, 22), (80, 24), (130, 38)])
@pytest.mark.parametrize("ahead", [True, False])
@pytest.mark.parametrize("other", [True, False])
async def test_ac236_the_update_window_names_another_onex_that_comes_first(
    monkeypatch: pytest.MonkeyPatch,
    updater: Updater,
    window: tuple[int, int],
    other: bool,
    ahead: bool,
) -> None:
    if ahead:
        keep(onex_root(), updates="load")
    monkeypatch.setattr(cli_tui, "_version", lambda: OLD, raising=False)
    updater.first = Path("/opt/other/bin/onex") if other else None
    made = app()
    async with made.run_test(size=window) as pilot:
        await start(pilot)
        await command(pilot, "update")
        assert await until(pilot, lambda: "Update now" in screen_text(made))
        await settle(pilot, 4)
        area = made.screen.query_one("#u-box").region
        rows = screen_lines(made)[area.y : area.bottom]
        inside = [row[area.x : area.right].strip(" │") for row in rows]
        shown = " ".join(" ".join(inside).split())
        assert ("When you type onex, /opt/other/bin/onex starts" in shown) is other, (
            shown
        )
        assert ("Remove the first one if you no longer need it." in shown) is other, (
            shown
        )
        assert NEW in shown
        assert updater.applied == 0, "nothing may be loaded before this is said"


@pytest.mark.parametrize("other", [True, False])
def test_ac236_nothing_is_loaded_quietly_when_another_onex_comes_first(
    updater: Updater, other: bool
) -> None:
    """The person hears it in the window first; a quiet load says nothing."""
    updater.first = Path("/opt/other/bin/onex") if other else None
    told: list[tuple[str, bool]] = []
    QuietLoad(lambda: updater, lambda *said: told.append(said))
    ends = time.monotonic() + 20
    while not told and time.monotonic() < ends:
        time.sleep(0.02)
    assert told == [(NEW, not other)]
    assert len(updater.ahead) == (0 if other else 1)
