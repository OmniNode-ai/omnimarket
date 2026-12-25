# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator wants "s starts and stops" and "Enter shows the log" (AC78).

Failure modes:
  D1  Internal service names, the models summary, or clipped panels appear.
  D2  Starting twice, stopping with x, or opening the log changes the wrong state.
  D3  A missing binary or stopped daemon looks like a stopped stack.
  D4  Starting a stopped stack never reaches its Compose project.
  D5  Refresh keeps stale service state, or a paused stack looks healthy.
  D6  Engine access errors give the wrong fix.
  D7  The last start log drops service output or reveals a credential.
  D8  The retry splits Docker Desktop, or the log footer leaves the last row.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    StackCliBackend,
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
    until,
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
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 40): below 30 rows
        # there is no blank row under the title.
        gap = 1 if size[1] >= 30 else 0
        assert left.region.y == made.screen.query_one("#page-title").region.bottom + gap
        # AC78 amended 2026-12-05 ("fit, pairs end together"): both panels end
        # on one row, where their words end, above the key line.
        assert right.region.bottom == left.region.bottom
        assert made.screen.query_one("#hint").region.y >= left.region.bottom + 1
        for panel in cards.values():
            lines = text_in(made, panel).splitlines()
            assert not lines[1].strip(" │")
            assert not lines[-2].strip(" │")
            assert lines[2].startswith("│  ")
        info = " ".join(text_in(made, right).replace("│", "").split())
        assert "You don't need this to delegate." in info
        # Amended 2026-12-24 (OMN-26620 AC223): the services as the page names them; the history is not kept there.
        assert (
            "It runs a message server and a database on this computer, for teams that host OmniNode themselves. Your tasks work the same without it."
            in info
        )
        assert "Needs Docker running." in info
        rows = text_in(made, left).splitlines()
        offsets = []
        for name, status in (
            ("Database", "● Ready"),
            ("Message server", "○ Starting"),
            ("Worker", "○ Stopped"),
        ):
            row = next(line for line in rows if name in line)
            offsets.append(row.index(status))
        assert len(set(offsets)) == 1
        assert not made.screen.query("#summary")
        assert "…" not in text_in(made, left) + text_in(made, right)
        assert (
            screen_lines(made)[-1].strip()
            # Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): r refresh,
            # a key Docker binds, is in its footer.
            == "s stop · r refresh · enter show log · esc back · ? keys"
        )


class _StackBackend(Backend):
    async def capture(self, argv, stdin=None):
        if argv[:2] == ("stack", "stop"):
            self._by_command[("stack", "status")] = '{"stack":[]}'
            # What `onex stack stop --json` prints when the stack stopped.
            self._by_command[("stack", "stop")] = json.dumps(
                {"ok": True, "note": "The stack is stopped.", "log": ""}
            )
        return await super().capture(argv, stdin)


async def test_docker_s_starts_and_stops(monkeypatch) -> None:
    """D2. A key cycle refreshes state and retains the last start log after stop."""
    backend = _StackBackend()
    # AC78 starts the same shipped Compose project as status and stop.
    starts = []

    async def started(cmd):
        starts.append(cmd)
        backend._by_command["stack", "status"] = json.dumps(
            {
                "stack": [{"name": "postgres", "state": "running"}],
                "started_at": datetime.now()
                .astimezone()
                .replace(hour=10, minute=4)
                .isoformat(),
            }
        )
        return 0, "", "Stack started successfully."

    monkeypatch.setattr(cli_stack, "run_compose", started)
    made = app(backend)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("s")
        await settle(pilot)
        assert "● Running since 10:04" in screen_text(made)
        # Amended 2026-12-08 (OMN-26620 amendment 24, the operator's choice): delete
        # keeps its meaning, remove, and on Docker it asks to remove the stack's
        # data; esc keeps it. Neither x nor delete stops the stack.
        await pilot.press("x", "delete")
        await settle(pilot)
        assert made.screen.query("#reset-word")
        await pilot.press("escape")
        await settle(pilot)
        assert ("stack", "stop", "--json") not in backend.calls
        assert not any(call[:2] == ("stack", "reset") for call in backend.calls)
        await pilot.press("s")
        await settle(pilot)
        await pilot.press("tab", "enter")  # AC40: stopping asks first
        await settle(pilot)
        assert ("stack", "stop", "--json") in backend.calls
        assert "○ Stopped" in screen_text(made)
        assert "Database" in screen_text(made)
        assert "Message server" in screen_text(made)
        await pilot.press("enter")
        await settle(pilot)
        assert "Stack started successfully." in screen_text(made)
        await pilot.press("escape")
        await settle(pilot)
        assert "Self-hosted stack" in screen_text(made)
        assert len(starts) == 1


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
    """D3. Real stack status preserves the compose failure for the first page paint;
    with Docker not installed the page says so on open (OMN-26689 AC2)."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")

    started: list[str] = []

    async def recording_start() -> tuple[int, str, str]:
        started.append("start")
        return 0, "", ""

    monkeypatch.setattr(cli_stack, "start_stack", recording_start)
    # Docker is not installed: the real `onex stack start` must stop before it starts a stack.
    monkeypatch.setattr(docker_engine, "_run", lambda *_, **__: (127, "", ""))
    _status, reason = unavailable_status
    backend = StackCliBackend(by_command=replies())
    made = app(backend)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await until(
            pilot, lambda: "Docker isn't installed," in screen_text(made), seconds=10.0
        )
        rows = screen_lines(made)
        y = next(
            (y for y, row in enumerate(rows) if "Docker isn't installed," in row), None
        )
        assert y is not None, screen_text(made)
        x = rows[y].index("Docker isn't installed,")
        assert same_colour(screen_cells(made)[y][x].fg, token("onex-dark", "warning"))
        body = " ".join(
            text_in(made, panels(made)["Self-hosted stack"]).replace("│", "").split()
        )
        assert "so get it at docker.com and press s." in body
        assert "Docker isn't running" not in body
        assert reason not in screen_text(made)
        await pilot.press("s")
        await until(
            pilot, lambda: ("stack", "start", "--json") in backend.calls, seconds=10.0
        )
        await settle(pilot, 16)
        assert "Docker isn't installed," in screen_text(made)
    # The key ran `onex stack start`, and nothing started a stack (a worker's
    # pytest.fail would be swallowed, so the calls are recorded and read here).
    assert ("stack", "start", "--json") in backend.calls
    assert started == []


async def test_stopped_stack_invokes_shipped_compose(tmp_path, monkeypatch):
    """A stopped stack must reach the Docker executable with the shipped project."""
    executable = tmp_path / "docker"
    executable.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$DOCKER_ARGV"\n')
    executable.chmod(0o755)
    argv = tmp_path / "argv"
    monkeypatch.setenv("DOCKER_ARGV", str(argv))
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    made = app()
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("s")
        await settle(pilot)
        assert argv.exists(), "Start never reached Docker Compose"
        assert argv.read_text().splitlines() == [
            "compose",
            "-f",
            str(cli_stack.COMPOSE_FILE),
            "up",
            "-d",
        ]


async def test_refresh_reads_external_service_change():
    backend = Backend()
    made = app(backend)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        assert "○ Stopped" in screen_text(made)
        backend._by_command["stack", "status"] = json.dumps(
            {
                "stack": [
                    {"name": name, "state": "running"}
                    for name in ("postgres", "redpanda")
                ]
            }
        )
        reads = backend.calls.count(("stack", "status", "--json"))
        await pilot.press("r")
        await settle(pilot)
        assert backend.calls.count(("stack", "status", "--json")) > reads
        assert "● Running" in screen_text(made)


def _assert_message_fits(made, selector):
    """Each authored line stays whole on the physical terminal."""
    widget = made.screen.query_one(selector)
    message = str(widget.render())
    assert message.strip()
    assert text_in(made, widget).splitlines() == message.splitlines()


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_paused_stack_is_impaired_and_stoppable(size):
    rows = [{"name": name, "state": "paused"} for name in ("postgres", "redpanda")]
    backend = Backend(
        by_command={**replies(), ("stack", "status"): json.dumps({"stack": rows})}
    )
    made = app(backend)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        assert "Not working" in str(made.screen.query_one("#xstate").render())
        _assert_message_fits(made, "#xstate")
        assert "s stop" in screen_lines(made)[-1]
        await pilot.press("s")
        await settle(pilot)
        await pilot.press("tab", "enter")  # AC40: stopping asks first
        await settle(pilot)
        assert ("stack", "stop", "--json") in backend.calls


@pytest.fixture(
    params=[
        (
            "permission denied accessing /var/run/docker.sock",
            "permission",
            "access to Docker",
        ),
        (
            "dial tcp 192.0.2.10:2375: connect: connection refused",
            "unavailable",
            "docker.com",
        ),
    ]
)
def engine_error(request, monkeypatch):
    reason, problem, fix = request.param

    async def failed(cmd):
        return 1, reason, ""

    monkeypatch.setattr(cli_stack, "run_compose", failed)
    # The engine says what compose's error says: Docker is down or refuses access.
    monkeypatch.setattr(cli_stack, "_engine_answer", lambda **_: (problem, reason))
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert result.exit_code == 0
    return result.output, problem, fix


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_engine_error_names_its_fix(engine_error, size):
    output, problem, fix = engine_error
    assert json.loads(output)["problem"] == problem
    made = app(Backend(by_command={**replies(), ("stack", "status"): output}))
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        assert fix in screen_text(made)
        if problem == "permission":
            _assert_message_fits(made, "#xstate")


@pytest.fixture
def failed_start(monkeypatch):
    async def failed(cmd):
        said = "Message server could not start. token=fixture-value"
        return 1, said, "Database started."

    monkeypatch.setattr(cli_stack, "run_compose", failed)

    return Backend()


async def test_failed_start_retains_both_streams(failed_start):
    made = app(failed_start)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("s")
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)
        assert "Database started." in screen_text(made)
        assert "Message server could not start." in screen_text(made)
        assert "fixture-value" not in screen_text(made)


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_failed_start_keeps_retry_instructions_whole(failed_start, size):
    made = app(failed_start)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("s")
        await settle(pilot)
        assert any("Start Docker" in line for line in screen_lines(made))
        _assert_message_fits(made, "#xnote")


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
async def test_log_footer_is_the_last_row(size):
    made = app()
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("enter")
        await settle(pilot)
        lines = screen_lines(made)
        assert lines[-1].strip() == "esc back · ? keys"
        assert not lines[-2].strip()
        assert made.screen.query_one("#docker-log").region.bottom == size[1] - 2


async def test_status_read_finishing_after_the_page_lost_its_widgets_is_quiet():
    """D9. A status read that finishes after the Docker page lost its widgets
    (the person left the tab while it loaded) must not raise and close the TUI.
    Walkthrough of c9008873 at 80x24 and 160x48: NoMatches '#xstate' at the
    update after the awaited read."""
    backend = Backend()
    made = app(backend)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot)
        docker = made.screen
        assert type(docker).__name__ == "DockerScreen"
        await docker.query_one("#dockerbox").remove()
        await docker._read_state()
        assert made.is_running
        assert made.return_code is None


async def test_docker_s_toggles_and_stop_asks(monkeypatch) -> None:
    """D10 (AC40). On a running stack, s asks before it stops; Esc keeps it
    running, and only Stop in the question stops it. x does nothing."""
    backend = _StackBackend()
    backend._by_command["stack", "status"] = json.dumps(
        {"stack": [{"name": "postgres", "state": "running"}]}
    )
    made = app(backend)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("x")
        await settle(pilot)
        assert ("stack", "stop", "--json") not in backend.calls
        await pilot.press("s")
        await settle(pilot)
        assert "Stop the stack?" in screen_text(made)
        assert ("stack", "stop", "--json") not in backend.calls
        await pilot.press("escape")
        await settle(pilot)
        assert ("stack", "stop", "--json") not in backend.calls
        assert "● Running" in screen_text(made)
        await pilot.press("s")
        await settle(pilot)
        await pilot.press("tab", "enter")
        await settle(pilot)
        assert ("stack", "stop", "--json") in backend.calls


async def test_ctrl_c_asks_while_work_runs(monkeypatch) -> None:
    """D11 (AC39). Ctrl+C while a Docker start runs asks "Stop it and quit?"
    first: Esc keeps onex open and the job running; Stop and quit quits. With
    nothing running, Ctrl+C still quits at once (checked elsewhere)."""
    import asyncio

    backend = _StackBackend()
    made = app(backend)
    release = asyncio.Event()

    async def slow_start(self):
        await release.wait()
        return "started"

    monkeypatch.setattr(type(made), "docker_start", slow_start)
    async with made.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await pilot.press("s")
        await settle(pilot)
        await pilot.press("ctrl+c")
        await settle(pilot)
        assert "Stop it and quit?" in screen_text(made)
        assert made.is_running
        await pilot.press("escape")
        await settle(pilot)
        assert made.is_running
        assert "Stop it and quit?" not in screen_text(made)
        await pilot.press("ctrl+c")
        await settle(pilot)
        await pilot.press("tab", "enter")
        await settle(pilot)
        assert made.return_code == 0
        release.set()
