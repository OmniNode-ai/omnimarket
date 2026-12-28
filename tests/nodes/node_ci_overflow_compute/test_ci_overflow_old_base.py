# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The answer depends on the request only: no clock, no environment."""

from __future__ import annotations

import datetime
import os
import time
from collections.abc import Callable
from typing import Any

import pytest

from omnimarket.nodes.node_ci_overflow_compute.handlers import (
    handler_ci_overflow_compute as handler,
)
from tests.nodes.node_ci_overflow_compute.test_ci_overflow_decision import (
    LONG_AGO,
    ONE_OVER,
    TWO_OVER,
    _request,
)

pytestmark = pytest.mark.unit

REQUESTS = [_request(TWO_OVER, LONG_AGO, held=11), _request(ONE_OVER, None)]
NAMES = ("TZ", "CI", "HOME", "OUTSIDE_MODE")


def _in_surroundings(
    monkeypatch: pytest.MonkeyPatch,
    decide: Callable[[Any], Any],
    year: int,
    value: str,
) -> list[Any]:
    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Clock:
            return cls(year, 1, 1, tzinfo=tz)

    with monkeypatch.context() as patch:
        for name in NAMES:
            patch.setenv(name, value)
        patch.setattr(time, "time", lambda: float(year))
        patch.setattr(datetime, "datetime", Clock)
        return [decide(request) for request in REQUESTS]


def _same_everywhere(
    monkeypatch: pytest.MonkeyPatch, decide: Callable[[Any], Any]
) -> None:
    first = _in_surroundings(monkeypatch, decide, 2001, "one")
    second = _in_surroundings(monkeypatch, decide, 2099, "two")
    assert first == second, "the answer depends on the machine"


def test_old_base_same_answer_with_another_clock_and_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _same_everywhere(monkeypatch, handler.decide)


def _reads_clock(request: Any) -> Any:
    answer = handler.decide(request)
    stale = datetime.datetime.now(datetime.UTC).year > request.now.year
    return answer.model_copy(update={"goes": False}) if stale else answer


def _reads_environment(request: Any) -> Any:
    answer = handler.decide(request)
    if os.environ.get("OUTSIDE_MODE") == "two":
        return answer.model_copy(update={"goes": False})
    return answer


@pytest.mark.parametrize("planted", [_reads_clock, _reads_environment])
def test_old_base_same_answer_refuses_a_body_that_reads_the_machine(
    monkeypatch: pytest.MonkeyPatch, planted: Callable[[Any], Any]
) -> None:
    with pytest.raises(AssertionError, match="depends on the machine"):
        _same_everywhere(monkeypatch, planted)
