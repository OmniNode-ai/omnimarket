# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Late gates keep their answers: long tracebacks and a timed-out second gate."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    HandlerRsdHandoverCheck,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    NotReadyError,
    TimeLimitError,
)

pytestmark = pytest.mark.unit

FACT = "deployment-fact-gate"


class _FakeRunner:
    """A runner answering per argv, with a short tail like the real one."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.root = Path("/repo")
        self._answers = answers

    def run(self, argv: list[str], _label: str) -> tuple[int, str]:
        answer = self._answers[argv[0]]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def tail(self, output: str) -> str:
        return "\n".join(output.splitlines()[-3:])


def _late_gates(answers: dict[str, Any]) -> tuple[list[str], list[str]]:
    notes: list[str] = []
    uncompleted: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handler_module, "_fact_gate_command", lambda *_: ["fact"])
        patch.setattr(handler_module, "_unimported_command", lambda *_: ["unimported"])
        HandlerRsdHandoverCheck()._late_gates(
            _FakeRunner(answers), "base", notes, uncompleted
        )
    return notes, uncompleted


def test_long_traceback_is_could_not_run_not_red() -> None:
    output = "Traceback (most recent call last):\n" + "\n".join(
        f'  File "<gate>", line {i}' for i in range(60)
    )
    notes, uncompleted = _late_gates({"fact": (1, output), "unimported": (0, "")})
    assert not any("red:" in note for note in notes), notes
    assert len(uncompleted) == 1, uncompleted
    assert FACT in uncompleted[0], uncompleted
    assert "could not run" in uncompleted[0], uncompleted
    # The shown text is tailed, so the first traceback line is not shown.
    assert "Traceback (most recent call last)" not in uncompleted[0], uncompleted


def test_red_first_gate_survives_second_gate_time_limit() -> None:
    with pytest.raises(NotReadyError) as caught:
        _late_gates(
            {"fact": (1, "1 failed"), "unimported": TimeLimitError("time limit")}
        )
    assert caught.value.item == FACT, caught.value
    assert "1 failed" in caught.value.tail, caught.value


def test_time_limit_with_no_red_still_raises() -> None:
    with pytest.raises(TimeLimitError):
        _late_gates({"fact": (0, ""), "unimported": TimeLimitError("time limit")})
