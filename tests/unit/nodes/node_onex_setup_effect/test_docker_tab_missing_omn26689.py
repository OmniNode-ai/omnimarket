"""Opening /docker with Docker not installed names that cause (OMN-26689 AC2).

Failure modes, from a 2026-12-15 review:
  missing_said_as_stopped   the tab opened with no Docker installed says "Docker isn't running"
                            (status reported missing as unavailable), so the cause is wrong (AC2)
  stopped_said_as_missing   the fix over-reaches and a stopped Docker is called not installed (AC2)
  status_json_changed       scripts reading `onex stack status --json` lose problem=unavailable
"""

from __future__ import annotations

import asyncio
import json

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_stack
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _Runner,
    _type,
)

pytestmark = pytest.mark.unit

_DAEMON_DOWN = (
    "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
    " Is the docker daemon running?"
)
_CASES = [
    pytest.param(
        127, "docker: command not found", "docker_missing", id="not-installed"
    ),
    pytest.param(1, _DAEMON_DOWN, "docker_unavailable", id="daemon-down"),
]


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch):
    """Fakes Docker's answer to the engine probe; compose fails as it would."""

    def set_answer(code: int, said: str) -> None:
        monkeypatch.setattr(cli_stack, "_engine", lambda *_a, **_k: (code, said, ""))

        async def compose(cmd: list[str]) -> tuple[int, str, str]:
            return 1, said, ""

        monkeypatch.setattr(cli_stack, "run_compose", compose)

    return set_answer


class _RealStatusRunner(_Runner):
    """Runs the real `onex stack status --json` in-process."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] != ("stack", "status"):
            return await super().capture(argv, stdin)
        self.calls.append(argv)
        self.stdins.append(stdin)

        def invoke() -> tuple[int, str, str]:
            result = CliRunner().invoke(cli_stack.stack_group, list(argv[1:]))
            return result.exit_code, result.stdout, ""

        return await asyncio.to_thread(invoke)


@pytest.mark.parametrize(("code", "said", "key"), _CASES)
async def test_ac2_the_tab_opened_without_docker_names_its_cause_and_fix(
    engine, code: int, said: str, key: str
) -> None:
    engine(code, said)
    words = tui_design().words
    runner = _RealStatusRunner([])
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        head = ""
        for _ in range(200):
            await pilot.pause()
            head = " ".join(str(app.screen.query_one("#xstate").render()).split())
            if "✗" in head:
                break
        engine_line = str(app.screen.query_one("#docker-engine").render())
    assert " ".join(words[key].split()) in head, head
    other = "docker_unavailable" if key == "docker_missing" else "docker_missing"
    assert " ".join(words[other].split()) not in head, head
    assert said not in head
    assert ("installed" in engine_line) is (key == "docker_missing"), engine_line


@pytest.mark.parametrize(("code", "said", "key"), _CASES)
def test_ac2_status_json_says_a_missing_docker_and_keeps_its_problem(
    engine, code: int, said: str, key: str
) -> None:
    engine(code, said)
    result = CliRunner().invoke(cli_stack.stack_group, ["status", "--json"])
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["problem"] == "unavailable"
    assert report["stack"] == []
    assert (report.get("docker") == "missing") is (key == "docker_missing"), report
    assert said not in result.stdout
