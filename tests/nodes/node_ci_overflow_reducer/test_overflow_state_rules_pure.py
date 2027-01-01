# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The answer depends on the state and the event only: no clock, no environment."""

from __future__ import annotations

import datetime
import os
import time
from collections.abc import Callable
from importlib import import_module
from typing import Any

import pytest

from tests.nodes.node_ci_overflow_reducer.support import (
    NODE_MODULE,
    N,
    ask,
    asked,
    at,
    day,
    decided,
    record,
    state,
    time_passed,
)

pytestmark = pytest.mark.unit

NAMES = ("TZ", "CI", "HOME", "OUTSIDE_MODE")


def _cases() -> list[tuple[Any, Any]]:
    question = ask()
    return [
        (None, asked(question)),
        (state(record("asked", question), today=day(runs=3)), decided(question)),
        (
            state(record("running", question), today=day(runs=3)),
            time_passed(at(12, 30)),
        ),
    ]


def _in_surroundings(
    monkeypatch: pytest.MonkeyPatch,
    reduce: Callable[[Any, Any], Any],
    year: int,
    value: str,
) -> list[Any]:
    cases = _cases()
    module = import_module(NODE_MODULE)

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Clock:
            return cls(year, 1, 1, tzinfo=tz)

        @classmethod
        def utcnow(cls) -> Clock:
            return cls(year, 1, 1)

    class Day(datetime.date):
        @classmethod
        def today(cls) -> Day:
            return cls(year, 1, 1)

    with monkeypatch.context() as patch:
        for name in NAMES:
            patch.setenv(name, value)
        patch.setattr(time, "time", lambda: float(year))
        patch.setattr(datetime, "datetime", Clock)
        patch.setattr(datetime, "date", Day)
        for name, fake in (("datetime", Clock), ("date", Day)):
            if isinstance(getattr(module, name, None), type):
                patch.setattr(module, name, fake)
        return [
            reduce(before, event).model_dump(mode="json") for before, event in cases
        ]


def _same_everywhere(
    monkeypatch: pytest.MonkeyPatch, reduce: Callable[[Any, Any], Any]
) -> None:
    first = _in_surroundings(monkeypatch, reduce, 2001, "one")
    second = _in_surroundings(monkeypatch, reduce, 2099, "two")
    assert first == second, "the answer depends on the machine"


def test_overflow_state_rules_same_answer_with_another_clock_and_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _same_everywhere(monkeypatch, N.reduce)


def _reads_clock(before: Any, event: Any) -> Any:
    answer = N.reduce(before, event)
    if datetime.datetime.now(datetime.UTC).year > event.at.year:
        reduced = answer.reduced.model_copy(update={"changed": False, "due": ()})
        return answer.model_copy(update={"reduced": reduced})
    return answer


def _reads_environment(before: Any, event: Any) -> Any:
    answer = N.reduce(before, event)
    if os.environ.get("OUTSIDE_MODE") == "two":
        return answer.model_copy(
            update={"reduced": answer.reduced.model_copy(update={"cause": "other"})}
        )
    return answer


@pytest.mark.parametrize("planted", [_reads_clock, _reads_environment])
def test_overflow_state_rules_refuses_a_body_that_reads_the_machine(
    monkeypatch: pytest.MonkeyPatch, planted: Callable[[Any, Any], Any]
) -> None:
    with pytest.raises(AssertionError, match="depends on the machine"):
        _same_everywhere(monkeypatch, planted)
