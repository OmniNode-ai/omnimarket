# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Text piped into onex goes along with the task when the line asks for it (OMN-26620 AC208).

``git diff | onex "review this"`` sent the question without the diff and said nothing.
At first every text on the input went along. Operator, 2026-12-24: that must not be. A
script that reads a file line by line gives onex the rest of that file, a provider would
charge for it, and the script would stop after one line. A ``-`` asks for the text.

These run the real command in an empty home and read what reaches a stand-in model.

Failure modes, listed before the code:

T1  the model gets the task without the text, a part of the text, or the two mixed up
T2  text that nobody asked to send goes along, or is taken from the next command of a
    script; or a task waits for an input on which nothing comes
T3  too much text is cut without a word, or a program that never ends holds onex for ever
T4  bytes that are no text reach the model, or letters are lost without a word
T5  the text is kept with the run, or a note about it stands in the JSON
T6  ``onex delegate -`` loses its task, which is read from the input
T7  the text is asked for and there is none: the task goes alone and is charged for, or
    onex waits at a terminal
T8  the text is longer than the model takes: onex says that its server is not running, asks
    it once more with the same text, or does not ask the next model
T9  the server states how much it takes, the text is longer, and onex ends with an error of
    its own instead of a sentence; or a small server gets no task at all
"""

from __future__ import annotations

import json
import os
import pty
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.onex_terminal import says_it_takes, takes_at_most
from tests.e2e.test_answer_in_parts_omn26620_a30 import _ONEX, TASK, _Machine, _Model
from tests.e2e.test_follow_up_omn26620_a30 import _files_with
from tests.e2e.test_only_own_models_omn26620_a32 import _add_provider

__all__ = ["pytestmark"]

pytestmark = pytest.mark.e2e

TEXT = """def shout(word):
    return word.upper()  # a marker word being quokkaberry
```
"""


@pytest.fixture
def model() -> Iterator[_Model]:
    one = _Model()
    yield one
    one.close()


@pytest.fixture
def machine(tmp_path: Path, model: _Model) -> _Machine:
    made = _Machine(tmp_path)
    made.add(model)
    return made


def _run(
    machine: _Machine, *words: str, piped: bytes
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [*_ONEX, *words],
        env=machine._environment,
        cwd=machine.where,
        input=piped,
        capture_output=True,
        timeout=300,
        check=False,
    )


def _said(model: _Model) -> str:
    """What the model was asked, in the last message of the first question."""
    assert model.asked, "no model was asked"
    said: str = model.asked[0]["messages"][-1]["content"]
    return said


def _document(run: subprocess.CompletedProcess[bytes]) -> dict[str, Any]:
    """What ``--json`` printed: one object, and nothing before or after it."""
    found: dict[str, Any] = json.loads(run.stdout)
    return found


def test_ac208_a_file_goes_along_with_a_task_in_quotes(
    machine: _Machine, model: _Model, tmp_path: Path
) -> None:
    """T1, T5: ``onex "task" - < file``."""
    run = _run(machine, TASK, "-", piped=TEXT.encode())

    assert run.returncode == 0, run.stderr[-2000:]
    said = _said(model)
    assert TEXT in said
    assert said.index(TEXT) < said.index(TASK), "the task comes last"
    assert "The 3 piped lines go along." in run.stderr.decode()
    assert "piped" not in run.stdout.decode()
    assert _files_with(TASK, tmp_path), "the positive control: the run is kept"
    assert _files_with("quokkaberry", tmp_path) == []


def test_ac208_the_dash_may_stand_before_a_task_that_starts_with_one(
    machine: _Machine, model: _Model
) -> None:
    """T1: ``onex - "--task" < file`` (OMN-26620 AC252)."""
    run = _run(machine, "-", f"--{TASK}", piped=TEXT.encode())

    assert run.returncode == 0, run.stderr[-2000:]
    said = _said(model)
    assert TEXT in said
    assert f"--{TASK}" in said
    assert "The 3 piped lines go along." in run.stderr.decode()


def test_ac208_a_long_text_goes_whole_and_the_json_stays_one_object(
    machine: _Machine, model: _Model
) -> None:
    """T1, T5: longer than a pipe holds at once."""
    long = "".join(f"line {number} of a long log\n" for number in range(6_000))
    run = _run(machine, "delegate", TASK, "-", "--json", piped=long.encode())

    assert _document(run)["result"]["response"], run.stderr[-2000:]
    assert long in _said(model)
    assert b"piped" not in run.stderr


def test_ac208_a_script_that_reads_a_file_line_by_line_runs_every_line(
    machine: _Machine, model: _Model
) -> None:
    """T2: each task goes alone, and what follows onex still finds the rest of the file."""
    tasks = [f"{TASK} It is number {name}." for name in ("one", "two", "three")]
    (machine.where / "tasks.txt").write_text("\n".join([*tasks, "the end", ""]))
    script = """
    { while read -r task && [ "$task" != "the end" ]; do
        "$@" delegate "$task" --json > answer.json || exit 3
      done; } < tasks.txt
    """
    run = subprocess.run(
        ["bash", "-c", script, "script", *_ONEX],
        env=machine._environment,
        cwd=machine.where,
        capture_output=True,
        timeout=300,
        check=False,
    )

    assert run.returncode == 0, run.stderr[-2000:]
    asked = [one["messages"][-1]["content"] for one in model.asked]
    assert [[task in said for task in tasks] for said in asked] == [
        [True, False, False],
        [False, True, False],
        [False, False, True],
    ]
    assert "the end" not in "".join(asked)


def test_ac208_a_task_does_not_wait_for_an_input_on_which_nothing_comes(
    machine: _Machine, model: _Model
) -> None:
    """T2: a program that starts onex may leave its own input open."""
    silent = subprocess.Popen(
        [*_ONEX, "delegate", TASK, "--json"],
        env=machine._environment,
        cwd=machine.where,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert silent.stdout is not None
        printed = silent.stdout.read()  # its input stays open all the while
        assert silent.wait(120) == 0
    finally:
        silent.kill()
        silent.communicate()

    assert json.loads(printed)["result"]["response"]
    assert "piped" not in _said(model)


def test_ac208_too_much_text_is_refused_and_no_model_is_asked(
    machine: _Machine, model: _Model
) -> None:
    """T3: a large file, and a program that never ends."""
    large = _run(machine, "delegate", TASK, "-", "--json", piped=b"a line\n" * 40_000)
    with subprocess.Popen(["yes"], stdout=subprocess.PIPE) as endless:
        never = subprocess.run(
            [*_ONEX, TASK, "-"],
            env=machine._environment,
            cwd=machine.where,
            stdin=endless.stdout,
            capture_output=True,
            timeout=300,
            check=False,
        )
        endless.kill()

    for run in (large, never):
        assert run.returncode == 2, run.stderr[-2000:]
        assert run.stdout == b""
        assert "256 KB" in run.stderr.decode()
    assert model.asked == []


LONG = b"a line of a long log\n" * 2_000


def test_ac208_a_text_that_is_too_long_for_the_model_is_said_to_be_that(
    machine: _Machine, model: _Model
) -> None:
    """T8: the model is there, and the next task finds it."""
    takes_at_most(model, 8_000)
    run = _run(machine, TASK, "-", piped=LONG)
    said = run.stderr.decode()
    assert run.returncode == 1, said
    assert run.stdout == b""
    assert "too long for your models" in said
    assert "did not respond" not in said
    assert len(model.asked) == 1, "it says the same again"

    told = _run(machine, "delegate", TASK, "-", "--json", piped=LONG)
    assert told.returncode == 1
    (attempt,) = _document(told)["result"]["terminal_payload"]["attempts"]
    assert attempt["failure_class"] == "context_too_large"
    assert b"too long for your models" not in told.stderr

    short = _run(machine, TASK, piped=b"")
    assert short.returncode == 0, short.stderr[-2000:]
    assert b"too long" not in short.stderr


def test_ac208_the_next_model_gets_a_text_that_is_too_long_for_the_first(
    machine: _Machine, model: _Model
) -> None:
    """T8: a provider, which is asked first, and a model of the person's own."""
    theirs = _Model("their-model")
    try:
        _add_provider(machine, theirs)
        takes_at_most(theirs, 8_000)
        run = _run(machine, TASK, "-", piped=LONG)
        assert run.returncode == 0, run.stderr[-2000:]
        assert LONG.decode() in _said(model)
        assert len(theirs.asked) == 1, "it says the same again"
        assert b"too long" not in run.stderr
    finally:
        theirs.close()


def _tasks(model: _Model) -> list[dict[str, Any]]:
    """The tasks among all that a server was asked: it is also asked to count a text."""
    return [asked for asked in model.asked if "max_tokens" in asked]


#: The same long text, fed in and as a part of the task itself.
WAYS = {"fed in": ((TASK, "-"), LONG), "typed": ((f"{TASK} {LONG.decode()}",), b"")}


@pytest.mark.parametrize("way", WAYS)
def test_ac208_a_text_longer_than_the_server_says_it_takes_goes_to_the_next_model(
    machine: _Machine, model: _Model, way: str
) -> None:
    """T9: both models are the person's own."""
    words, piped = WAYS[way]
    says_it_takes(model, 4_096)
    larger = _Model("larger-model")
    try:
        machine.add(larger)
        run = _run(machine, *words, piped=piped)
        assert run.returncode == 0, run.stderr[-2000:]
        assert _tasks(model) == [], "it has no room for this text"
        (asked,) = _tasks(larger)
        assert LONG.decode().strip() in asked["messages"][-1]["content"]
        assert b"too long" not in run.stderr
    finally:
        larger.close()


@pytest.mark.parametrize("way", WAYS)
def test_ac208_a_text_longer_than_the_only_server_takes_is_said_to_be_that(
    machine: _Machine, model: _Model, way: str
) -> None:
    """T9: with one model, in words and in the JSON; a short task still finds it."""
    words, piped = WAYS[way]
    says_it_takes(model, 4_096)
    run = _run(machine, *words, piped=piped)
    said = run.stderr.decode()
    assert run.returncode == 1, said
    assert run.stdout == b""
    assert "too long for your models" in said, said

    told = _run(machine, "delegate", *words, "--json", piped=piped)
    assert told.returncode == 1
    (attempt,) = _document(told)["result"]["terminal_payload"]["attempts"]
    assert attempt["failure_class"] == "context_too_large"
    assert attempt["cost_usd"] == 0
    assert _tasks(model) == []

    short = _run(machine, TASK, piped=b"")
    assert short.returncode == 0, short.stderr[-2000:]
    (asked,) = _tasks(model)
    assert asked["max_tokens"] < 4_096, "the answer has to fit as well"


def test_ac208_the_answer_gets_the_room_that_a_fed_in_text_leaves(
    machine: _Machine, model: _Model
) -> None:
    """T9: the server takes the text, but not the text and the usual answer together."""
    says_it_takes(model, 16_384)
    run = _run(machine, TASK, "-", piped=LONG)
    assert run.returncode == 0, run.stderr[-2000:]
    (asked,) = _tasks(model)
    assert LONG.decode() in asked["messages"][-1]["content"]


def test_ac208_bytes_that_are_no_text_are_refused(
    machine: _Machine, model: _Model
) -> None:
    """T4: a picture. Text in an older encoding still goes along, and onex says that
    some of its letters did not."""
    picture = _run(machine, TASK, "-", piped=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

    assert picture.returncode == 2
    assert picture.stdout == b""
    assert "not text" in picture.stderr.decode()
    assert model.asked == []

    older = _run(machine, TASK, "-", piped="caf\u00e9 quokkaberry".encode("latin-1"))
    assert older.returncode == 0, older.stderr[-2000:]
    assert "quokkaberry" in _said(model)
    said = "The piped line goes along. Its characters that are not UTF-8 were replaced."
    assert said in older.stderr.decode()


def test_ac208_a_task_that_is_read_from_the_input_stays_the_task(
    machine: _Machine, model: _Model
) -> None:
    """T6."""
    run = _run(machine, "delegate", "-", "--json", piped=TASK.encode())

    assert _document(run)["result"]["response"], run.stderr[-2000:]
    assert _said(model).count(TASK) == 1
    assert "piped" not in _said(model)


def test_ac208_a_task_that_misses_its_text_is_not_sent(
    machine: _Machine, model: _Model
) -> None:
    """T7: a program that printed nothing, and a terminal, where nothing is piped in."""
    nothing = _run(machine, TASK, "-", piped=b"")
    keys, inside = pty.openpty()
    try:
        typed = subprocess.run(
            [*_ONEX, TASK, "-"],
            env=machine._environment,
            cwd=machine.where,
            stdin=inside,
            capture_output=True,
            timeout=120,
            check=False,
        )
    finally:
        os.close(inside)
        os.close(keys)

    for run in (nothing, typed):
        assert run.returncode == 2, run.stderr[-2000:]
        assert run.stdout == b""
        assert "Nothing was piped in" in run.stderr.decode()
    assert model.asked == []
