# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator wants "s starts and stops" and "Enter shows the log" (AC78).

Failure modes:
  D1  Internal service names, the models summary, or clipped panels appear.
  D2  Starting twice, stopping with x, or opening the log changes the wrong state.
  D3  A missing binary or stopped daemon looks like a stopped stack.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_stack
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    panels,
    replies,
    screen_lines,
    screen_text,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    same_colour,
    screen_cells,
    token,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_docker_plain_names(size: tuple[int, int]) -> None:
    """D1. Aligned service rows, the full explanation and footer fit both sizes."""
    data = {
        "stack": [
            {"name": "postgres", "state": "running"},
            {"name": "redpanda", "state": "starting"},
            {"name": "worker", "state": "exited"},
        ]
    }
    backend = Backend(by_command={**replies(), ("stack", "status"): json.dumps(data)})
    made = app(backend)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        cards = panels(made)
        assert set(cards) == {"Self-hosted stack", "What it is"}
        left, right = cards["Self-hosted stack"], cards["What it is"]
        assert right.region.x == left.region.right + 1
        assert left.region.y == made.screen.query_one("#page-title").region.bottom + 1
        assert made.screen.query_one("#hint").region.y == left.region.bottom + 1
        for panel in cards.values():
            lines = text_in(made, panel).splitlines()
            assert not lines[1].strip(" │")
            assert not lines[-2].strip(" │")
            assert lines[2].startswith("│  ")
        info = " ".join(text_in(made, right).replace("│", "").split())
        assert "You don't need this to delegate." in info
        assert (
            "Start it to keep task history and events on this computer instead of OmniNode's cloud."
            in info
        )
        assert "Needs Docker running." in info
        rows = text_in(made, left).splitlines()
        offsets = []
        for name, status in (
            ("Database", "● Ready"),
            ("Event bus", "○ Not tested"),
            ("Worker", "○ Stopped"),
        ):
            row = next(line for line in rows if name in line)
            offsets.append(row.index(status))
        assert len(set(offsets)) == 1
        assert not made.screen.query("#summary")
        assert "…" not in text_in(made, left) + text_in(made, right)
        assert (
            screen_lines(made)[-1].strip()
            == "s stop · enter show log · esc back · ? keys"
        )


class _StackBackend(Backend):
    async def capture(self, argv, stdin=None):
        if argv[:2] == ("setup", "--path"):
            self._by_command[("setup", "--path")] = "Stack started successfully."
            self._by_command[("stack", "status")] = json.dumps(
                {
                    "stack": [{"name": "postgres", "state": "running"}],
                    "started_at": datetime.now()
                    .astimezone()
                    .replace(hour=10, minute=4)
                    .isoformat(),
                }
            )
        elif argv[:2] == ("stack", "stop"):
            self._by_command[("stack", "status")] = '{"stack":[]}'
        return await super().capture(argv, stdin)


async def test_docker_s_starts_and_stops() -> None:
    """D2. A key cycle refreshes state and retains the last start log after stop."""
    backend = _StackBackend()
    made = app(backend)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("s")
        await settle(pilot)
        assert "● Running since 10:04" in screen_text(made)
        await pilot.press("x", "delete")
        await settle(pilot)
        assert ("stack", "stop") not in backend.calls
        await pilot.press("s")
        await settle(pilot)
        assert ("stack", "stop") in backend.calls
        assert "○ Stopped" in screen_text(made)
        assert "Database" in screen_text(made)
        assert "Event bus" in screen_text(made)
        await pilot.press("enter")
        await settle(pilot)
        assert "Stack started successfully." in screen_text(made)
        await pilot.press("escape")
        await settle(pilot)
        assert "Self-hosted stack" in screen_text(made)
        assert sum(call[0] == "setup" for call in backend.calls) == 1


@pytest.fixture(
    params=[(127, "docker not found"), (1, "Cannot connect to the Docker daemon")]
)
def unavailable_status(request, monkeypatch):
    code, reason = request.param

    async def unavailable(cmd):
        return code, reason, ""

    monkeypatch.setattr(cli_stack, "run_compose", unavailable)
    status = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert status.exit_code == 0, status.exception
    return status.output, reason


async def test_docker_missing_says_so(
    unavailable_status, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D3. Real stack status preserves the compose failure for the first page paint."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")
    status, reason = unavailable_status
    backend = Backend(by_command={**replies(), ("stack", "status"): status})
    made = app(backend)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        rows = screen_lines(made)
        y = next(
            (y for y, row in enumerate(rows) if "Docker isn't running." in row), None
        )
        assert y is not None, screen_text(made)
        x = rows[y].index("Docker isn't running.")
        assert same_colour(screen_cells(made)[y][x].fg, token("onex-dark", "warning"))
        body = " ".join(
            text_in(made, panels(made)["Self-hosted stack"]).replace("│", "").split()
        )
        assert "Open Docker Desktop, or get it at docker.com, then press s." in body
        assert reason not in screen_text(made)
        await pilot.press("s")
        await settle(pilot)
        assert not any(call[0] == "setup" for call in backend.calls)
        assert "Docker isn't running." in screen_text(made)
