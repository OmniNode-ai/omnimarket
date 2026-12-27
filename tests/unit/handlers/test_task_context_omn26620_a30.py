# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC201 and AC202: what goes to the model with a task, besides its own words.

"Make it shorter" says nothing without the task before it, so the onex TUI gives the run of
a follow-up the tasks answered before it, who gave those answers, and the text of the files
the person chose with ``@``.

Failure modes:
  C1  the task before it, or its answer, is missing or comes after the new task.
  C2  it grows past the size limit, and the model's server refuses the whole task.
  C3  the wrong ones are left out: the oldest go first, and never half of an answer.
  C4  the last answer alone is too long, and nobody hears that it was left out.
  C5  a run that was given nothing, or half of it, takes something for an earlier task.
  C6  the programs a run starts find it too.
  C7  a file that is chosen goes without its name, or its text ends the block early.
  C8  who gave the earlier answers is lost on the way, or read from an address that is
      another provider's.
  C9  a provider that did not give the answers is asked: one on another port of the same
      computer, or one whose address holds no server name while nobody is known to have
      given them.
"""

from __future__ import annotations

import io
import json
import os
import sys
from collections.abc import Iterator

import pytest

from omnimarket.handlers import task_context
from omnimarket.handlers.delegation_model_scope import earlier_answers_skip_reason
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.handlers.task_context import (
    ChosenFile,
    Exchange,
    TaskContext,
    connect,
    fitting,
    given,
    server_in,
    with_context,
)

__all__ = ["pytestmark"]

pytestmark = pytest.mark.unit

POEM = Exchange("Write a poem about a lock file", "It holds the door until I am done.")
SUM = Exchange("What does add do?", "It adds two numbers.")


@pytest.fixture(autouse=True)
def nothing_given(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(task_context.ON_STDIN, raising=False)
    connect()
    yield
    monkeypatch.delenv(task_context.ON_STDIN, raising=False)
    connect()


def _give(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """Hand a run ``text`` as the TUI does."""
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(text.encode())))
    monkeypatch.setenv(task_context.ON_STDIN, "1")
    connect()


def _size(context: TaskContext, task: str) -> int:
    return len(with_context(task, context).encode())


def test_ac201_the_task_before_it_and_its_answer_come_first() -> None:
    """C1."""
    said = with_context("Make it shorter", TaskContext(earlier=(SUM, POEM)))
    places = [
        said.index(words)
        for words in (SUM.task, SUM.answer, POEM.task, POEM.answer, "Make it shorter")
    ]
    assert places == sorted(places)
    assert said.endswith("Make it shorter")


def test_a_first_task_is_sent_as_it_was_typed() -> None:
    assert with_context("What does add do?", TaskContext()) == "What does add do?"


@pytest.mark.parametrize("room", [0, 1, 40, 200])
def test_ac201_the_oldest_are_left_out_first_and_each_goes_whole(room: int) -> None:
    """C2, C3: letters of more than one byte count as what they are."""
    task = "Make it shorter"
    many = tuple(
        Exchange(f"task {number} é", f"answer {number} - ü" * 5) for number in range(9)
    )
    most = _size(TaskContext(earlier=many[-1:]), task) + room
    for limits in ((most, 10**6), (10**6, most)):
        kept = fitting(TaskContext(earlier=many), task, *limits).earlier
        assert kept
        assert kept == many[-len(kept) :]
        assert _size(TaskContext(earlier=kept), task) <= most
        more = TaskContext(earlier=many[-len(kept) - 1 :])
        assert _size(more, task) > most


def test_ac201_an_answer_that_is_too_long_alone_is_left_out() -> None:
    """C4: the older one is not sent in its place, for the new task is not about it."""
    long = Exchange("Write it all down", "word " * 5000)
    both = TaskContext(earlier=(SUM, long))
    assert fitting(both, "Make it shorter", 9000, 9000) == TaskContext()
    kept = fitting(both, "Make it shorter", 90000, 9000)
    assert kept == TaskContext(earlier=(long,))


def test_ac201_who_gave_the_answers_goes_with_them() -> None:
    """C8: also when the oldest are left out."""
    whole = TaskContext(earlier=(POEM, SUM), answered_at="models.example.test")
    most = _size(TaskContext(earlier=(SUM,)), "Make it shorter")
    kept = fitting(whole, "Make it shorter", most, most)
    assert kept == TaskContext(earlier=(SUM,), answered_at="models.example.test")


@pytest.mark.parametrize(
    ("address", "server"),
    [
        ("https://Models.Example.test/api/v1/chat/completions", "models.example.test"),
        ("http://127.0.0.1:11434/v1", "127.0.0.1:11434"),
        ("https://name:word@models.example.test/v1", "models.example.test"),
        ("https://models.example.test@other.example.test/v1", "other.example.test"),
        ("a-provider", ""),
        ("http://[broken", ""),
        ("", ""),
    ],
)
def test_ac201_the_server_in_an_address(address: str, server: str) -> None:
    """C8: its port counts, for two servers on one computer are not the same."""
    assert server_in(address) == server


@pytest.mark.parametrize(
    ("address", "tier", "answered_at", "asked"),
    [
        ("https://models.example.test/v1", "cheap", "models.example.test", True),
        ("https://models.example.test/v1", "cheap", "other.example.test", False),
        ("https://models.example.test/v1", "cheap", "", False),
        ("http://127.0.0.1:18000/v1", "cheap", "127.0.0.1:19000", False),
        ("A_NAME_WITHOUT_AN_ADDRESS", "cheap", "", False),
        ("http://127.0.0.1:18000/v1", "local", "", True),
    ],
)
def test_ac201_who_may_get_the_earlier_answers(
    address: str, tier: str, answered_at: str, asked: bool
) -> None:
    """C9: a model of the person's own, and the one server that gave all of them."""
    backend = ModelResolvedDelegationBackend(
        backend_id="a-provider",
        model_id="a-model",
        endpoint_ref=address,
        tier=tier,
        max_tokens=128,
        timeout_ms=1000,
    )

    def reason(context: TaskContext) -> str | None:
        return earlier_answers_skip_reason(
            backend, context, is_local_rung=lambda _: False
        )

    assert (
        reason(TaskContext(earlier=(SUM,), answered_at=answered_at)) is None
    ) is asked
    chosen = TaskContext(files=(ChosenFile("a.py", "x = 1"),))
    assert reason(chosen) is None, "nothing earlier goes along"


def test_ac202_a_chosen_file_goes_before_an_earlier_task() -> None:
    """C2: the person named the file for this task, so it is the last to be left out."""
    file = ChosenFile("src/app.py", "x = 1\n" * 200)
    most = _size(TaskContext(files=(file,)), "Explain it")
    both = TaskContext(earlier=(SUM,), files=(file,))
    assert fitting(both, "Explain it", most, most) == TaskContext(files=(file,))
    kept = fitting(both, "Explain it", most - 1, most)
    assert kept == TaskContext(earlier=(SUM,))


def test_ac202_a_file_goes_with_its_name_and_cannot_end_its_own_block() -> None:
    """C7: the text of a Markdown file holds the marks that end a block."""
    readme = ChosenFile("README.md", "Run it:\n```\nmake\n```\nDone.")
    said = with_context("Explain it", TaskContext(files=(readme,)))
    assert "README.md" in said
    assert readme.text in said
    before, after = said.split(readme.text)
    fence = before.rstrip("\n").splitlines()[-1]
    marks = fence[: len(fence) - len(fence.lstrip("`"))]
    assert len(marks) > 3
    assert after.lstrip("\n").splitlines()[0] == marks


def test_ac201_a_run_gets_what_the_tui_gave_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """C6: and only the run itself, not the programs it starts."""
    context = TaskContext(
        earlier=(SUM, POEM),
        files=(ChosenFile("a.py", "x = 1"),),
        answered_at="models.example.test",
    )
    _give(monkeypatch, context.to_text())
    assert given() == context
    assert task_context.ON_STDIN not in os.environ


@pytest.mark.parametrize(
    "text",
    [
        "",
        '{"earlier": [{"task": "What',
        "[]",
        '{"earlier": 3}',
        '{"earlier": [{"task": "no answer"}]}',
        json.dumps({"earlier": [{"task": 1, "answer": 2}]}),
        json.dumps({"earlier": [{"task": "a", "answer": "b"}], "answered_at": 3}),
    ],
)
def test_ac201_half_of_it_is_nothing(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """C5."""
    _give(monkeypatch, text)
    assert given() == TaskContext()


def test_ac201_a_run_that_was_given_nothing_has_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C5: what is piped into a command typed in a terminal is not taken for it."""
    piped = io.TextIOWrapper(io.BytesIO(TaskContext(earlier=(SUM,)).to_text().encode()))
    monkeypatch.setattr(sys, "stdin", piped)
    connect()
    assert given() == TaskContext()
    assert piped.read()  # left for the command
    monkeypatch.setattr(sys, "stdin", None)  # started with its input closed
    monkeypatch.setenv(task_context.ON_STDIN, "1")
    connect()
    assert given() == TaskContext()
