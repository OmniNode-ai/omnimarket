# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``-`` that asks for the piped text, wherever it stands in the line (OMN-26620 AC208).

These run the customer's launcher with a real file or pipe as its input, and read the line
that omnibase_core's cli is given to run. ``tests/e2e/test_piped_text_omn26620_a32.py``
runs the whole command.

Failure modes, listed before the code:

S1  the ``-`` counts in one place of the line only, or it is handed on and click refuses it
S2  the ``-`` of an option, or of a task that is read from the input, is taken for it
S3  text that was piped in stays behind and nothing says so
S4  a script is told that at every line of the file that it reads
S5  a person waits for a slow program and does not know what for, or is told so when
    nothing is waited for
S6  an empty line counts as text, and the task is sent without what it is about
S7  one word with a ``-`` is refused as a mistyped command
S8  the ``-`` before a task without ``delegate`` is not read (OMN-26620 AC252), or not when
    the task itself starts with a dash
S9  a dash inside a word, or inside the task, is taken for it
"""

from __future__ import annotations

import importlib
import os
import pty
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import copy_context
from pathlib import Path
from types import ModuleType
from typing import IO

import click
import pytest

from omnimarket.handlers import model_process, piped_text, task_context

pytestmark = pytest.mark.unit

TEXT = "+ a line of a diff\n"
STAYS = "is not sent"


def _launcher() -> ModuleType:
    return importlib.import_module("omnimarket.nodes.node_onex_sign_in_effect.launcher")


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("ONEX_ENV", "ONEX_ENVIRONMENTS_FILE", task_context.ON_STDIN):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(model_process, "load_ahead", lambda: None)


@pytest.fixture
def person(monkeypatch: pytest.MonkeyPatch) -> None:
    """Somebody reads what onex says beside the answer."""
    monkeypatch.setattr(_launcher(), "_person_reads_stderr", lambda: True)


@pytest.fixture
def fed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str], IO[str]]]:
    """Give onex a file with this text as its input."""
    opened: list[IO[str]] = []

    def give(text: str) -> IO[str]:
        (tmp_path / "input").write_text(text, encoding="utf-8")
        opened.append((tmp_path / "input").open(encoding="utf-8"))
        monkeypatch.setattr(sys, "stdin", opened[-1])
        return opened[-1]

    yield give
    for one in opened:
        one.close()


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Callable[..., tuple[list[str], list[str]]]:
    """The line that is handed on, and the texts that go along with its task."""
    seen: list[tuple[list[str], list[str]]] = []

    def hand_over(args: list[str]) -> None:
        texts = [one.text for one in task_context.given().texts]
        seen.append((list(args), texts))

    monkeypatch.setattr(_launcher(), "hand_over", hand_over)

    def typed(*words: str) -> tuple[list[str], list[str]]:
        # In a context of its own: in the program, each line has a process of its own.
        copy_context().run(_launcher().main, list(words))
        return seen[-1]

    return typed


def _read(line: list[str]) -> dict[str, object]:
    """The task and the options of a line, as its own command reads them."""
    from omnibase_core.cli.cli_commands import cli

    words = [word for word in line if word != "--verbose"]
    command: click.Command = cli
    ctx = click.Context(cli)
    while isinstance(command, click.Group):
        found = command.get_command(ctx, words.pop(0))
        assert found is not None
        command, ctx = found, click.Context(found, parent=ctx)
    values, left, _ = command.make_parser(ctx).parse_args(words)
    assert left == []
    return dict(values)


@pytest.mark.parametrize(
    ("typed", "task", "options"),
    [
        (["review this", "-"], "review this", {}),
        (["review this", "-", "--json"], "review this", {"force_json": True}),
        (["review this", "--json", "-"], "review this", {"force_json": True}),
        (["--verbose", "review this", "-"], "review this", {}),
        (["--why does this fail?", "-"], "--why does this fail?", {}),
        (["delegate", "review", "-"], "review", {}),
        (["delegate", "-", "review"], "review", {}),
        (
            ["delegate", "review", "--backend-id", "local-url", "-"],
            "review",
            {"backend_id": "local-url"},
        ),
        (["cloud", "delegate", "review", "-"], "review", {}),
        (
            ["delegate", "--backend-id", "-", "review", "-"],
            "review",
            {"backend_id": "-"},
        ),
        (["summarize", "-"], "summarize", {}),
        (["summarize", "--json", "-"], "summarize", {"force_json": True}),
    ],
)
def test_ac208_the_dash_asks_for_the_text(
    typed: list[str],
    task: str,
    options: dict[str, object],
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
) -> None:
    """S1, S7."""
    fed(TEXT)
    line, texts = run(*typed)
    assert texts == [TEXT]
    read = _read(line)
    assert read["prompt"] == task
    assert {name: read.get(name) for name in options} == options


@pytest.mark.parametrize(
    ("typed", "task", "options"),
    [
        (["-", "review this"], "review this", {}),
        (["-", "summarize"], "summarize", {}),
        (["-", "review this", "--json"], "review this", {"force_json": True}),
        (["-", "--why does this fail?"], "--why does this fail?", {}),
        (
            ["--verbose", "-", "--why does this fail?", "--json"],
            "--why does this fail?",
            {"force_json": True},
        ),
        # The first word is an option with a space in its value, and not the task.
        (
            ["-", "--backend-id=my server", "review this"],
            "review this",
            {"backend_id": "my server"},
        ),
    ],
)
def test_ac208_the_dash_may_stand_before_the_task(
    typed: list[str],
    task: str,
    options: dict[str, object],
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
) -> None:
    """S8."""
    fed(TEXT)
    line, texts = run(*typed)
    assert texts == [TEXT]
    read = _read(line)
    assert read["prompt"] == task
    assert {name: read.get(name) for name in options} == options


@pytest.mark.parametrize(
    "typed",
    [
        ["review this"],
        ["delegate", "review", "--json"],
        ["delegate", "-"],
        ["delegate", "-", "--json"],
        ["delegate", "--prompt-file", "-"],
        ["delegate", "-", "-"],
        ["models", "list"],
        ["models", "-"],
        ["review-this please"],
        ["why - does this fail?"],
        ["review this-"],
        ["--why does this fail?"],
        ["delegate", "review-this"],
        ["delegate", "-review this"],
        ["-", "--json"],  # an option, and no task of one word
    ],
)
def test_ac208_without_it_the_input_is_left_alone(
    typed: list[str],
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
) -> None:
    """S2, S9: the command itself reads a task that stands on the input."""
    source = fed(TEXT)
    line, texts = run(*typed)
    assert texts == []
    assert line[-len(typed) :] == typed or line[-1] == typed[-1]
    assert line.count("-") == typed.count("-")
    assert source.read() == TEXT


@pytest.mark.usefixtures("person")
def test_ac208_text_that_stays_behind_is_named(
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S3: a file, and a pipe, also for a task that itself starts with a dash; nothing is
    said when the task was on the input, or when it went along."""
    fed(TEXT)
    run("--why does this fail?")
    assert STAYS in capsys.readouterr().err

    fed(TEXT)
    run("review this")
    said = capsys.readouterr().err
    assert STAYS in said
    assert 'onex "review this" -' in said

    read, write = os.pipe()
    os.write(write, TEXT.encode())
    with os.fdopen(read) as pipe, os.fdopen(write, "w"):
        monkeypatch.setattr(sys, "stdin", pipe)
        run("delegate", "review", "--json")
        assert STAYS in capsys.readouterr().err

    for typed in (
        ["review this", "-"],
        ["delegate", "-"],
        ["delegate", "--prompt-file=-"],
        ["models", "list"],
    ):
        fed(TEXT)
        run(*typed)
        assert STAYS not in capsys.readouterr().err


def test_ac208_only_a_person_is_told(
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S4: a program reads what onex says together with the answer."""
    fed(TEXT)
    run("review this")
    assert capsys.readouterr().err == ""


@pytest.mark.usefixtures("person")
def test_ac208_a_script_is_not_told_at_every_line(
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S4: the file was begun by the script; and an input with nothing on it."""
    source = fed("first task\nsecond task\n")
    os.lseek(source.fileno(), len("first task\n"), os.SEEK_SET)
    run("first task")
    assert STAYS not in capsys.readouterr().err

    read, write = os.pipe()
    with os.fdopen(read) as pipe, os.fdopen(write, "w"):
        for silent in (pipe, fed(""), None):
            monkeypatch.setattr(sys, "stdin", silent)
            run("review this")
            assert STAYS not in capsys.readouterr().err


@pytest.mark.usefixtures("person")
def test_ac208_keys_typed_ahead_are_no_piped_text(
    run: Callable[..., tuple[list[str], list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S4: at a terminal, where the next command is typed while onex starts."""
    keys, inside = pty.openpty()
    os.write(keys, b"ls\n")
    with os.fdopen(inside) as terminal, os.fdopen(keys, "w"):
        monkeypatch.setattr(sys, "stdin", terminal)
        run("review this")
    assert STAYS not in capsys.readouterr().err


@pytest.mark.parametrize("text", ["", "\n \n"])
def test_ac208_an_empty_line_is_no_text(
    text: str,
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S6."""
    fed(text)
    with pytest.raises(SystemExit) as ended:
        run("review this", "-")
    assert ended.value.code == 2
    assert "Nothing was piped in" in capsys.readouterr().err


def test_ac208_several_words_without_quotes_are_named_as_before(
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S7: the reason names the quotes, not the options of ``onex delegate``."""
    fed(TEXT)
    with pytest.raises(SystemExit) as ended:
        run("fix", "this", "-")
    assert ended.value.code == 2
    assert "use quotes: onex 'fix this' -" in capsys.readouterr().err


@pytest.mark.usefixtures("person")
def test_ac208_a_slow_program_is_waited_for_and_named(
    run: Callable[..., tuple[list[str], list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S5."""
    monkeypatch.setattr(piped_text, "_PATIENCE", 0.05)
    told = threading.Event()
    echo = click.echo

    def hear(message: object = None, **options: object) -> None:
        echo(message, **options)
        if "Waiting" in str(message):
            told.set()

    monkeypatch.setattr(click, "echo", hear)
    read, write = os.pipe()

    def slowly() -> None:
        with os.fdopen(write, "w") as pipe:
            told.wait(30)
            pipe.write(TEXT)

    writer = threading.Thread(target=slowly)
    writer.start()
    with os.fdopen(read) as pipe:
        monkeypatch.setattr(sys, "stdin", pipe)
        _, texts = run("review this", "-")
    writer.join()
    assert told.is_set()
    assert texts == [TEXT]
    said = capsys.readouterr().err
    assert said.index("ctrl+c") < said.index("The piped line goes along.")


def test_ac208_the_waiting_is_named_only_to_a_person_and_while_it_lasts(
    fed: Callable[[str], IO[str]],
    run: Callable[..., tuple[list[str], list[str]]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S5."""
    # Longer than any loaded machine needs to read the file, so only a notice that
    # outlives its read is seen.
    monkeypatch.setattr(piped_text, "_PATIENCE", 1.0)
    monkeypatch.setattr(_launcher(), "_person_reads_stderr", lambda: True)
    fed(TEXT)
    run("review this", "-")
    time.sleep(1.5)
    assert "Waiting" not in capsys.readouterr().err

    monkeypatch.setattr(piped_text, "_PATIENCE", 0.05)
    monkeypatch.setattr(_launcher(), "_person_reads_stderr", lambda: False)
    read, write = os.pipe()

    def slowly() -> None:
        with os.fdopen(write, "w") as pipe:
            time.sleep(0.3)
            pipe.write(TEXT)

    writer = threading.Thread(target=slowly)
    writer.start()
    with os.fdopen(read) as pipe:
        monkeypatch.setattr(sys, "stdin", pipe)
        _, texts = run("review this", "-")
    writer.join()
    assert texts == [TEXT]
    assert "Waiting" not in capsys.readouterr().err
