# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The `onex stack` clauses a 2026-12-15 review found no test for (OMN-26620 AC160, AC162, AC164).

Failure modes, from that review of the merged stack commands:
  plain_stop_quits_docker      `onex stack stop` (no --docker) quits Docker Desktop on macOS (AC160)
  quit_after_failed_stop       `stop --docker` quits Docker although the stack did not stop (AC160)
  json_quits_unconfirmed       `stop --docker --json` quits Docker with no --yes, so nobody chose it (AC160)
  no_upper_line_cap            `onex stack logs --lines` takes any number, so the cap is not held (AC162)
  l_key_shows_docker_text      the l key with Docker off shows Docker's or the runner's own text (AC162)
  status_shows_docker_text     a failed `onex stack status` prints Docker's own text, a path or a code (AC164)
  failure_without_fix          a failed stack command prints a line that names no next step (AC164)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack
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

#: Docker's own text for a failed command: a path, an error code and a daemon word.
DOCKER_TEXT = (
    "Error response from daemon: driver failed programming external connectivity "
    "on endpoint onex-self-hosted-postgres-1 (/var/run/docker.sock): errno 98 EADDRINUSE"
)
LEAKS = ("/var/run/docker.sock", "errno", "EADDRINUSE", "Error response from daemon")
#: Each failure sentence names its next step with one of these (AC164 "with the fix").
NEXT_STEPS = (
    "try again",
    "run onex",
    "run docker",
    "quit it from",
    "check your",
    "check that",
    "check the",
)
QUIT_DOCKER = ("docker desktop stop", "quit app")


class FakeCompose:
    """Records every compose argv; answers from a table keyed by words in the argv."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.answers: dict[str, tuple[int, str, str]] = {}

    async def run(self, cmd: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        joined = " ".join(cmd)
        for key, reply in self.answers.items():
            if key in joined:
                return reply
        return 0, "", ""


@pytest.fixture
def compose(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeCompose:
    fake = FakeCompose()
    monkeypatch.setattr(cli_stack, "run_compose", fake.run)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_stack, "_sleep", lambda _s: None, raising=False)
    return fake


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Docker answers (engine and compose part); every engine argv is recorded."""
    ran: list[list[str]] = []

    def answer(cmd: list[str], **_: object) -> tuple[int, str, str]:
        ran.append(list(cmd))
        if cmd[:2] == ["docker", "info"]:
            return 0, "", "27.3.1"
        return 0, "", "v2.29.7"

    monkeypatch.setattr(docker_engine, "_run", answer)
    return ran


def _invoke(args: list[str], stdin: str | None = None) -> Result:
    return CliRunner().invoke(cli_stack.stack_group, args, input=stdin)


def _lines(result: Result) -> list[str]:
    return [line for line in result.output.splitlines() if line.strip()]


def _quit_calls(ran: list[list[str]]) -> list[str]:
    return [" ".join(c) for c in ran if any(q in " ".join(c) for q in QUIT_DOCKER)]


# AC160 ----------------------------------------------------------------------


def test_ac160_quit_detector_sees_a_confirmed_quit(
    compose: FakeCompose, engine: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Positive control: the detector the AC160 tests use does see a quit."""
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    result = _invoke(["stop", "--docker"], stdin="y\n")
    assert result.exit_code == 0, result.output
    assert _quit_calls(engine), engine


def test_ac160_plain_stop_never_quits_docker(
    compose: FakeCompose, engine: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    result = _invoke(["stop"])
    assert result.exit_code == 0, result.output
    assert any(c[-1:] == ["down"] for c in compose.calls), compose.calls
    assert _quit_calls(engine) == []


def test_ac160_stop_docker_after_a_failed_stop_leaves_docker_running(
    compose: FakeCompose, engine: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    compose.answers[" down"] = (1, DOCKER_TEXT, "")
    result = _invoke(["stop", "--docker"], stdin="y\n")
    assert result.exit_code != 0
    assert _quit_calls(engine) == []
    assert not any(leak in result.output for leak in LEAKS), result.output


def test_ac160_stop_docker_json_without_yes_quits_nothing(
    compose: FakeCompose, engine: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    result = _invoke(["stop", "--docker", "--json"])
    assert _quit_calls(engine) == []
    assert compose.calls == []
    report = json.loads(result.output)
    assert report["ok"] is False
    assert report["note"] == tui_design().words["stack_docker_quit_kept"]


# AC162 ----------------------------------------------------------------------


def test_ac162_logs_holds_its_upper_line_cap(
    compose: FakeCompose, engine: list[list[str]]
) -> None:
    refused = _invoke(["logs", "database", "--lines", "5001"])
    assert refused.exit_code != 0
    assert compose.calls == []
    held = _invoke(["logs", "database", "--lines", "5000"])
    assert held.exit_code == 0, held.output
    assert compose.calls[-1][-3:] == ["--tail", "5000", "postgres"], compose.calls


async def test_ac162_l_with_docker_off_is_one_plain_line() -> None:
    backend = Backend(
        fail=(("stack", "logs"),),
        by_command={
            **replies(),
            ("stack", "status"): '{"stack": [], "problem": "unavailable"}',
        },
    )
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 12)
        await pilot.press("l")
        await settle(pilot, 12)
        text = screen_text(made)
    flat = " ".join(text.replace("\u2502", " ").split())
    assert " ".join(tui_design().words["docker_logs_failed"].split()) in flat
    # The stub runner's own failure text stands in for Docker's: it never shows.
    assert "the provider refused it" not in text


# AC164 ----------------------------------------------------------------------


def test_ac164_status_with_docker_off_is_one_plain_line(
    compose: FakeCompose, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose.answers[" ps"] = (1, DOCKER_TEXT, "")
    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda *_, **__: (
            1,
            "Cannot connect to the Docker daemon at " + DOCKER_TEXT,
            "",
        ),
    )
    result = _invoke(["status"])
    assert not any(leak in result.output for leak in LEAKS), result.output
    assert _lines(result) == [tui_design().words["stack_status_unavailable"]]


@pytest.mark.parametrize(
    ("args", "verb", "key"),
    [
        (["start"], "up", "stack_start_failed"),
        (["stop"], "down", "stack_stop_failed"),
        (["restart"], "restart", "stack_restart_failed"),
        (["logs", "database"], "logs", "stack_logs_failed"),
        (["reset", "--yes"], "down", "stack_reset_failed"),
    ],
)
def test_ac164_each_failure_line_names_its_next_step(
    compose: FakeCompose,
    engine: list[list[str]],
    args: list[str],
    verb: str,
    key: str,
) -> None:
    compose.answers[" " + verb] = (1, DOCKER_TEXT, "")
    result = _invoke(args)
    assert result.exit_code != 0
    shown = _lines(result)
    assert len(shown) == 1, result.output
    sentence = tui_design().words[key]
    # click's own "Error: " lead-in is the only text allowed around the sentence.
    assert shown[0] in (sentence, f"Error: {sentence}"), (shown, sentence)
    assert any(step in sentence.lower() for step in NEXT_STEPS), sentence
