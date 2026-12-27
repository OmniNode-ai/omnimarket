# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A debug drawer shows what a running delegation is doing (OMN-19998).

Operator 2026-12-01: "I have been sitting at delegating for 75 seconds... I
have no idea what is going on ... a debug mode where you can essentially see
the logs, like a drawer open up". The drawer reads the log lines the
``onex delegate`` command already writes (its stderr); it is never a second
engine. The status line names the current step and its seconds, not a bare
"delegating".

Failure modes:
  D1  no key or /debug opens a drawer while a delegation runs.
  D2  the drawer shows no step line from the command's own log.
  D3  the status line says only "delegating…", with no step or seconds.
  D4  the drawer stays open after the key is pressed again, or after /debug.
  D5  after the run, the receipt's attempts (model, rung, retries) are not shown.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import pytest
from textual.widgets import Static

from omnimarket.handlers.run_progress import RunProgress
from omnimarket.nodes.node_onex_setup_effect.cli_tui import ModelTuiStatus, OnexTui
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_cancel import _ask

pytestmark = pytest.mark.unit

_ATTEMPTS = [
    {
        "backend_id": "local-h201-4090-chat",
        "model_id": "Qwen3.8-27B",
        "tier": "local",
        "acceptance_decision": "climb",
        "acceptance_reason": "provider_call_failed",
        "attempt_kind": "first_try",
    },
    {
        "backend_id": "local-omnipc2-chat",
        "model_id": "Qwen3.8-27B",
        "tier": "local",
        "acceptance_decision": "accept",
        "acceptance_reason": "accepted",
        "attempt_kind": "whole_escalation",
    },
]
_DOCUMENT = json.dumps(
    {
        "run_id": "06dab229-ccef-47c0-9f90-5b9dae6e3d15",
        "result": {
            "response": "done",
            "model_name": "Qwen3.8-27B",
            "metrics": {"latency_ms": 1200},
            "terminal_payload": {"payload": {"attempts": _ATTEMPTS}},
        },
    }
)


class _LiveRunner:
    """A delegation that writes log lines as it runs, then answers on release."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.calls: list[tuple[str, ...]] = []

    async def capture_live(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
        hear: Callable[[RunProgress], None] | None = None,  # OMN-26620 AC197
    ) -> tuple[int, str, str]:
        self.calls.append(argv)
        emit("dispatching: run 06dab229 to onex.cmd.omnimarket.delegate-skill.v1")
        await self.release.wait()
        return 0, _DOCUMENT, ""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        return 0, "", ""

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        return 0

    def in_terminal(self, argv: tuple[str, ...]) -> int:
        return 0


async def _status() -> ModelTuiStatus:
    return ModelTuiStatus(model="slow-27b", delegation="off")


def _drawer(app: OnexTui) -> Static:
    return app.query_one("#drawer", Static)


def _status_line(app: OnexTui) -> str:
    return str(app.query_one("#status").render())


async def _running(pilot, runner: _LiveRunner) -> None:
    await _ask(pilot, "create a small calculator app")
    for _ in range(40):
        await pilot.pause(0.05)
        if runner.calls:
            break
    await pilot.pause(0.2)


async def test_the_key_opens_a_drawer_with_the_commands_log_lines() -> None:
    """D1, D2, D4."""
    runner = _LiveRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 40)) as pilot:
        await _running(pilot, runner)
        assert not _drawer(app).display
        await pilot.press("f2")
        await pilot.pause(0.1)
        assert _drawer(app).display
        shown = str(_drawer(app).render())
        assert "dispatching" in shown
        await pilot.press("f2")
        await pilot.pause(0.1)
        assert not _drawer(app).display
        runner.release.set()


async def test_the_debug_command_toggles_the_drawer() -> None:
    """D1, D4."""
    runner = _LiveRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 40)) as pilot:
        await _running(pilot, runner)
        await _ask(pilot, "/debug")
        await pilot.pause(0.1)
        assert _drawer(app).display
        await _ask(pilot, "/debug")
        await pilot.pause(0.1)
        assert not _drawer(app).display
        runner.release.set()


async def test_the_status_line_names_the_step_and_its_seconds() -> None:
    """D3."""
    runner = _LiveRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 40)) as pilot:
        await _running(pilot, runner)
        line = _status_line(app)
        assert "dispatching" in line
        assert "delegating…" not in line
        assert "s" in line.split("dispatching", 1)[1]
        runner.release.set()


async def test_the_drawer_lists_the_receipts_attempts_after_the_run() -> None:
    """D5."""
    runner = _LiveRunner()
    app = OnexTui(root=_root, runner=runner, load_status=_status)
    async with app.run_test(size=(140, 40)) as pilot:
        await _running(pilot, runner)
        await pilot.press("f2")
        runner.release.set()
        await pilot.pause(0.5)
        shown = str(_drawer(app).render())
        assert "local-h201-4090-chat" in shown
        assert "climb" in shown
        assert "local-omnipc2-chat" in shown
