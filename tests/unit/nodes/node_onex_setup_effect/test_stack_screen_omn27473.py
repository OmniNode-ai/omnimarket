# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The self-host stack screen reads a running Docker as running, waits on readiness and refreshes itself (OMN-27473).

Failure modes, written before the change (onex 0.0.4 test video):
  unreadable_while_up     Docker answers but the screen says "Couldn't read the stack" (AC1)
  starting_not_named      a starting service reads "Not tested", not its state (AC1)
  fixed_two_minute_wait   the wait for Docker gives up at 120 s and shows no progress (AC2)
  no_refresh              the screen stays on "Docker isn't running" after Docker starts (AC3)
  raw_or_two_sentences    the Docker-down line is two sentences, or carries docker's own text (AC4)
"""

from __future__ import annotations

import asyncio
import json

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack, cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    replies,
    screen_text,
    settle,
    start,
)

__all__ = ["offline", "pytestmark"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

DOWN = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?"
ODD = "request returned 500 Internal Server Error for API route and version http://%2Fvar%2Frun%2Fdocker.sock/v1.47/containers/json"
PS_ROWS = "\n".join(
    json.dumps(row)
    for row in (
        {"Service": "postgres", "State": "running", "Health": "healthy"},
        {"Service": "redpanda", "State": "restarting"},
        {"Service": "extra", "State": "exited"},
    )
)


class Daemon:
    """A fake docker: the engine calls and compose ps, with a clock the test moves."""

    def __init__(self, up_at: float = 0.0, ps: tuple[int, str, str] | None = None):
        self.t = 0.0
        self.up_at = up_at
        self.ps = ps or (0, "", PS_ROWS)
        self.engine_calls: list[list[str]] = []

    def engine(self, cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
        self.engine_calls.append(list(cmd))
        if cmd[:2] == ["docker", "info"]:
            return (0, "", "27.0") if self.t >= self.up_at else (1, DOWN, "")
        return 0, "", ""

    async def compose(self, cmd: list[str]) -> tuple[int, str, str]:
        return self.ps


def _fake(monkeypatch: pytest.MonkeyPatch, daemon: Daemon) -> None:
    monkeypatch.setattr(docker_engine, "_run", daemon.engine)
    monkeypatch.setattr(cli_stack, "run_compose", daemon.compose)
    monkeypatch.setattr(cli_stack, "_now", lambda: daemon.t)
    monkeypatch.setattr(
        cli_stack, "_sleep", lambda s: setattr(daemon, "t", daemon.t + s)
    )


def _status() -> dict[str, object]:
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


# AC1 ------------------------------------------------------------------------


def test_ac1_status_with_an_answering_daemon_names_each_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake(monkeypatch, Daemon())
    report = _status()
    assert "problem" not in report
    assert {(r["name"], r["state"]) for r in report["stack"]} == {  # type: ignore[attr-defined]
        ("postgres", "running"),
        ("redpanda", "starting"),
        ("extra", "exited"),
    }


def test_ac1_a_compose_error_onex_does_not_know_is_not_unreadable_while_docker_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake(monkeypatch, Daemon(ps=(1, ODD, "")))
    report = _status()
    assert report.get("problem") is None
    assert report["stack"] == []


async def test_ac1_the_screen_shows_each_service_state_and_no_read_failure() -> None:
    status = {
        "stack": [
            {"name": "postgres", "state": "running"},
            {"name": "redpanda", "state": "starting"},
            {"name": "extra", "state": "exited"},
        ]
    }
    backend = Backend(by_command={**replies(), ("stack", "status"): json.dumps(status)})
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 12)
        text = screen_text(made)
    for shown in ("Ready", "Starting", "Stopped"):
        assert shown in text, text
    assert "Couldn't read" not in text
    assert "did not start" not in text.lower().replace("did not start within", "")


# AC2 ------------------------------------------------------------------------


def test_ac2_the_wait_follows_the_daemon_past_two_minutes_and_shows_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    daemon = Daemon(up_at=150.0)
    _fake(monkeypatch, daemon)
    result = CliRunner().invoke(cli_stack.stack_group, ["start"])
    assert "Docker did not start" not in result.output, result.output
    assert "Waiting for Docker" in result.output, result.output
    assert daemon.t >= 150.0
    assert any(c[:2] == ["docker", "info"] for c in daemon.engine_calls)


# AC3 ------------------------------------------------------------------------


async def test_ac3_the_screen_refreshes_by_itself_when_docker_comes_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_tui, "_DOCKER_POLL_S", 0.05, raising=False)
    down = {"stack": [], "problem": "unavailable"}
    up = {"stack": [{"name": "postgres", "state": "running"}]}
    backend = Backend(by_command={**replies(), ("stack", "status"): json.dumps(down)})
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 12)
        before = screen_text(made)
        assert "Docker isn't running" in before, before
        backend._by_command[("stack", "status")] = json.dumps(up)  # Docker comes up
        await asyncio.sleep(0.4)  # one refresh interval, no key press
        await settle(pilot, 12)
        after = screen_text(made)
    assert after != before
    assert "Ready" in after, after
    assert "Docker isn't running" not in after


# AC4 ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("info", "ps"),
    [
        ((1, DOWN, ""), (1, DOWN, "")),  # daemon down
        ((127, "", ""), (127, "", "")),  # docker not found
        ((1, DOWN, ""), (1, ODD, "")),  # daemon down, compose says something odd
    ],
)
def test_ac4_docker_not_running_says_unavailable_never_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    info: tuple[int, str, str],
    ps: tuple[int, str, str],
) -> None:
    daemon = Daemon(ps=ps)
    _fake(monkeypatch, daemon)
    monkeypatch.setattr(docker_engine, "_run", lambda *_, **__: info)
    assert _status()["problem"] == "unavailable"


def test_ac4_the_docker_down_line_is_one_sentence_with_cause_and_fix() -> None:
    line = str(tui_design().words["docker_unavailable"])
    assert ". " not in line, line
    assert line.endswith("."), line
    assert "isn't running" in line
    assert "start Docker" in line
    for raw in ("daemon", "docker.sock", "errno", "Error response"):
        assert raw not in line
