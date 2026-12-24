# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC201 and AC202: what the model gets when a task follows another one.

These run the real ``onex delegate`` in an empty home, started as the onex TUI starts it,
and read the messages that reach a stand-in model server.

Failure modes:
  F1  the follow-up reaches the model without the task before it, without its answer, or
      with the new task somewhere in the middle.
  F2  the model that is asked after a refused answer gets less than the first one.
  F3  what onex keeps of the run holds the earlier answer, so a private answer is stored
      again with every follow-up, or the run is listed under the earlier task's words.
  F4  the earlier words decide which kind of task it is, and the wrong checks refuse it.
  F5  what a model of the person's own answered goes to a provider with the follow-up,
      because the provider is asked first, or because the own model fails.
  F6  the provider that gave the earlier answers does not get the follow-up, or it gets
      answers that somebody else gave.
  F7  when nobody may get it, the run is sent all the same, or ends without the reason.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.task_context import (
    ON_STDIN,
    STAYS,
    ChosenFile,
    Exchange,
    TaskContext,
    server_in,
)
from omnimarket.nodes.node_onex_setup_effect.tui_base import _failure_reason
from tests.e2e.test_answer_in_parts_omn26620_a30 import (
    _ONEX,
    MODEL,
    NO,
    SECOND,
    _Machine,
    _Model,
)

__all__ = ["pytestmark"]

pytestmark = pytest.mark.e2e

BEFORE = Exchange(
    "What does this function do? def add(a, b): return a + b",
    "It adds two numbers, a marker word being quokkaberry.",
)
FILE = ChosenFile("src/app.py", "GREETING = 'a marker word being fennelwick'\n")
TASK = "What did you say before? Say it in fewer words."


@pytest.fixture
def start() -> Iterator[Callable[..., _Model]]:
    made: list[_Model] = []

    def _start(*names: str) -> _Model:
        made.append(_Model(*names))
        return made[-1]

    yield _start
    for one in made:
        one.close()


def _add_provider(machine: _Machine, one: _Model) -> None:
    """A provider with a key, at an address of its own, that is asked before all others."""
    words = ("openai_compatible", "--url", one.url, "--model", one.name)
    added = subprocess.run(
        [*_ONEX, "models", "add", *words],
        env=machine._environment,
        cwd=machine.home,
        input="the key of this test\n",
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert added.returncode == 0, added.stderr[-2000:]
    first = machine.onex("models", "first", "openai_compatible", one.name)
    assert first.returncode == 0, first.stderr[-2000:]
    one.asked.clear()


def _follow_up(machine: _Machine, context: TaskContext) -> dict[str, Any]:
    run = subprocess.run(
        [*_ONEX, "delegate", TASK, "--json"],
        env={**machine._environment, ON_STDIN: "1"},
        cwd=machine.where,
        input=context.to_text(),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    begin = run.stdout.find("{")
    assert begin >= 0, run.stderr[-2000:]
    document: dict[str, Any] = json.loads(run.stdout[begin:])
    return document


def _files_with(words: str, folder: Path) -> list[str]:
    return [
        str(path.relative_to(folder))
        for path in folder.rglob("*")
        if path.is_file() and words.encode() in path.read_bytes()
    ]


def test_ac201_the_model_gets_the_task_before_it_and_its_answer(
    tmp_path: Path, start: Callable[..., _Model]
) -> None:
    """F1, F2, F3, F4: the first model's answer is refused, so a second one is asked."""
    machine = _Machine(tmp_path)
    first, second = start(), start(SECOND)
    machine.add(first)
    machine.add(second)
    first.words = NO

    document = _follow_up(machine, TaskContext(earlier=(BEFORE,), files=(FILE,)))

    assert document["result"]["model_name"] == SECOND, document
    for asked in (*first.asked, *second.asked):
        said = asked["messages"][-1]["content"]
        parts = (FILE.path, FILE.text, BEFORE.task, BEFORE.answer, TASK)
        places = [said.find(words) for words in parts]
        assert -1 not in places
        assert places == sorted(places)
    assert first.asked
    assert second.asked
    assert _files_with(TASK, tmp_path), "the positive control: the run is kept"
    assert not _files_with("quokkaberry", tmp_path)
    assert not _files_with("fennelwick", tmp_path)


def test_ac201_what_an_own_model_said_goes_to_no_provider(
    tmp_path: Path, start: Callable[..., _Model]
) -> None:
    """F5: not as the first choice, and not as the last one either."""
    machine = _Machine(tmp_path)
    own, theirs = start(), start(SECOND)
    machine.add(own)
    _add_provider(machine, theirs)
    alone = _follow_up(machine, TaskContext())
    assert alone["result"]["model_name"] == SECOND, "the provider is not asked first"
    assert not own.asked

    theirs.asked.clear()
    before = TaskContext(earlier=(BEFORE,), answered_at=server_in(own.url))
    document = _follow_up(machine, before)
    assert document["result"]["model_name"] == MODEL
    assert BEFORE.answer in own.asked[-1]["messages"][-1]["content"]
    assert not theirs.asked

    first = machine.onex("models", "first", "local", MODEL)
    assert first.returncode == 0, first.stderr[-2000:]
    own.asked.clear()
    own.words = NO
    document = _follow_up(machine, before)
    assert own.asked
    assert not theirs.asked
    # The reason the onex TUI reads is the failure of the model that was asked.
    assert STAYS not in str(_failure_reason(document))


def test_ac201_a_provider_gets_back_what_it_said_itself(
    tmp_path: Path, start: Callable[..., _Model]
) -> None:
    """F6: and nothing of a talk in which another model had a part."""
    machine = _Machine(tmp_path)
    own, theirs = start(), start(SECOND)
    machine.add(own)
    _add_provider(machine, theirs)
    same = TaskContext(earlier=(BEFORE,), answered_at=server_in(theirs.url))
    assert _follow_up(machine, same)["result"]["model_name"] == SECOND
    assert BEFORE.answer in theirs.asked[-1]["messages"][-1]["content"]

    theirs.asked.clear()
    mixed = _follow_up(machine, TaskContext(earlier=(BEFORE,)))
    assert mixed["result"]["model_name"] == MODEL
    assert not theirs.asked


def test_ac201_a_follow_up_that_nobody_may_get_is_refused(
    tmp_path: Path, start: Callable[..., _Model]
) -> None:
    """F7: with a file alone, which the person chose for this task, nothing is refused."""
    machine = _Machine(tmp_path)
    theirs = start(SECOND)
    _add_provider(machine, theirs)
    with_file = TaskContext(files=(FILE,), answered_at="elsewhere.example.test")
    assert _follow_up(machine, with_file)["result"]["model_name"] == SECOND

    theirs.asked.clear()
    before = TaskContext(earlier=(BEFORE,), answered_at="elsewhere.example.test")
    document = _follow_up(machine, before)
    assert STAYS in str(_failure_reason(document))
    assert not (document.get("result") or {}).get("response")
    assert not theirs.asked
