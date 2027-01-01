# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex stack` does everything the self-hosted stack needs (OMN-26620 amendment 24, AC158-AC164).

Failure modes, written before the change (amendment 24):
  data_lost_on_stop        stop then start loses the database: compose declares no volumes (AC158)
  docker_not_started       Docker installed but off: onex only says "Open Docker Desktop" (AC159)
  sudo_or_password         onex runs sudo or waits on a password prompt on Linux (AC159)
  docker_quit_unasked      quitting Docker stops every container without asking (AC160)
  cli_tui_differ           the onex CLI and the /docker keys run different compose commands (AC161)
  no_start_on_cli          `onex stack start` / `restart` / `logs` / `reset` do not exist (AC161, AC162, AC163)
  reset_without_word       reset removes data without the typed word, or removes another project's volume (AC163)
  docker_text_shown        a failure prints docker's own text, a path or an error code (AC164)
  compose_part_missing     Docker present without compose: no plain line (AC164)
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

import pytest
import yaml
from click.testing import CliRunner, Result

from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack
from tests.helpers.operating_limits import STACK_LIMITS

pytestmark = pytest.mark.unit

#: docker's own text for a failed command: a path, an error code and a daemon word.
DOCKER_TEXT = (
    "Error response from daemon: driver failed programming external connectivity "
    "on endpoint onex-self-hosted-postgres-1 (/var/run/docker.sock): errno 98 EADDRINUSE"
)
LEAKS = ("/var/run/docker.sock", "errno", "EADDRINUSE", "Error response from daemon")


class FakeDocker:
    """Records every docker argv; answers from a table keyed by the argv's verb words."""

    def __init__(self, answers: dict[str, tuple[int, str, str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.answers = answers or {}

    def answer(self, cmd: list[str]) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        joined = " ".join(cmd)
        for key, reply in self.answers.items():
            if key in joined:
                return reply
        return 0, "", ""

    async def run(self, cmd: list[str]) -> tuple[int, str, str]:
        return self.answer(cmd)

    def compose_verbs(self) -> list[list[str]]:
        """The argv after `-f <compose file>` of every compose call."""
        out = []
        for cmd in self.calls:
            if cmd[:2] == ["docker", "compose"] and "-f" in cmd:
                out.append(cmd[cmd.index("-f") + 2 :])
        return out


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeDocker:
    fake = FakeDocker()
    monkeypatch.setattr(cli_stack, "run_compose", fake.run)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_stack, "_sleep", lambda _s: None, raising=False)

    def no_real_docker(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
        pytest.fail(f"a test reached the real docker: {cmd}")

    monkeypatch.setattr(docker_engine, "_run", no_real_docker, raising=False)
    return fake


def _invoke(args: list[str], stdin: str | None = None) -> Result:
    return CliRunner().invoke(cli_stack.stack_group, args, input=stdin)


def _record(
    calls: list[list[str]], cmd: list[str], reply: tuple[int, str, str]
) -> tuple[int, str, str]:
    calls.append(list(cmd))
    return reply


# AC158 ----------------------------------------------------------------------


def test_ac158_compose_names_a_volume_for_each_service_store() -> None:
    spec = yaml.safe_load(cli_stack.COMPOSE_FILE.read_text())
    named = spec.get("volumes") or {}
    mounts = {
        service: [
            m.split(":", 1) for m in body.get("volumes", []) if isinstance(m, str)
        ]
        for service, body in spec["services"].items()
    }
    assert ["onex-postgres-data", "/var/lib/postgresql/data"] in mounts["postgres"]
    assert ["onex-redpanda-data", "/var/lib/redpanda/data"] in mounts["redpanda"]
    assert {"onex-postgres-data", "onex-redpanda-data"} <= set(named)


def test_ac158_stop_never_removes_the_volumes(
    docker: FakeDocker, engine_up: None
) -> None:
    result = _invoke(["stop"])
    assert result.exit_code == 0, result.output
    assert docker.compose_verbs() == [["down"]]


# AC159 ----------------------------------------------------------------------


def test_ac159_start_starts_docker_desktop_first_on_macos(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    state = {"up": False}

    def engine(cmd: list[str]) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if joined.startswith("docker desktop start"):
            state["up"] = True
            return 0, "", ""
        if joined.startswith("docker info"):
            return (
                (0, "", "27.3.1")
                if state["up"]
                else (
                    1,
                    "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?",
                    "",
                )
            )
        return 0, "", ""

    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda cmd, **_: _record(docker.calls, cmd, engine(cmd)),
    )
    result = _invoke(["start"])
    assert result.exit_code == 0, result.output
    joined = [" ".join(c) for c in docker.calls]
    assert "docker desktop start" in joined
    assert joined.index("docker desktop start") < next(
        i for i, c in enumerate(joined) if c.endswith("up -d")
    )


def test_ac159_start_waits_at_most_the_ceiling_then_says_so(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    clock = {"t": 0.0}
    monkeypatch.setattr(cli_stack, "_now", lambda: clock["t"])
    monkeypatch.setattr(
        cli_stack, "_sleep", lambda s: clock.__setitem__("t", clock["t"] + s)
    )
    planted = (
        "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
        "Is the docker daemon running? errno 61 EADDRINUSE Error response from daemon"
    )
    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda cmd, **_: (
            (1, planted, "") if cmd[:2] == ["docker", "info"] else (0, "", "")
        ),
    )
    result = _invoke(["start"])
    assert result.exit_code != 0
    assert (
        STACK_LIMITS["docker_wait_s"] <= clock["t"] <= STACK_LIMITS["docker_wait_s"] + 5
    )
    assert docker.compose_verbs() == []
    assert "Docker did not start" in result.output
    assert not any(leak in result.output for leak in LEAKS), result.output
    assert "Cannot connect" not in result.output
    log = (tmp_path / ".onex" / "logs" / "stack.log").read_text()
    assert "/var/run/docker.sock" in log
    assert "EADDRINUSE" in log


def test_ac159_the_wait_never_passes_the_ceiling_when_docker_hangs(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review w3-rev2 note 1: each Docker call has its own time limit (30 s for
    docker info, 120 s for docker desktop start), so a Docker that hangs on every
    call made the wait run past 150 s. Each call now gets only the time left."""
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    clock = {"t": 0.0, "started": -1.0}
    monkeypatch.setattr(cli_stack, "_now", lambda: clock["t"])
    monkeypatch.setattr(
        cli_stack, "_sleep", lambda s: clock.__setitem__("t", clock["t"] + s)
    )

    def run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if joined.startswith("docker desktop start"):
            clock["started"] = clock["t"]
        if clock["started"] >= 0:
            # A Docker that hangs: every call after the start uses its whole limit.
            clock["t"] += timeout
        if cmd[:2] == ["docker", "info"]:
            return 1, "Cannot connect to the Docker daemon.", ""
        return 0, "", ""

    monkeypatch.setattr(docker_engine, "_run", run)
    result = _invoke(["start"])
    assert result.exit_code != 0
    assert clock["started"] >= 0, "docker desktop start never ran"
    waited = clock["t"] - clock["started"]
    # _left rounds the time left up to a whole second, so the last call may end
    # up to one second past the limit, never more.
    assert waited <= STACK_LIMITS["docker_wait_s"] + 1, waited
    assert "Docker did not start" in result.output
    assert docker.compose_verbs() == []


def test_ac159_on_linux_onex_runs_nothing_and_shows_the_command(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "linux")
    ran: list[list[str]] = []

    def run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
        ran.append(list(cmd))
        if cmd[:2] == ["docker", "info"]:
            return (
                1,
                "Cannot connect to the Docker daemon at unix:///var/run/docker.sock.",
                "",
            )
        return 0, "", ""

    monkeypatch.setattr(docker_engine, "_run", run)
    result = _invoke(["start"])
    assert result.exit_code != 0
    assert "sudo systemctl start docker" in result.output
    assert not any("sudo" in c or "systemctl" in c for cmd in ran for c in cmd)
    assert docker.compose_verbs() == []


def test_ac159_docker_not_installed_says_where_to_get_it(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(docker_engine, "_run", lambda *_, **__: (127, "", ""))
    result = _invoke(["start"])
    assert result.exit_code != 0
    hosts = {
        urlparse(word).hostname
        for word in result.output.split()
        if word.startswith("https://")
    }
    assert hosts & {"www.docker.com", "docs.docker.com"}, result.output
    assert docker.compose_verbs() == []


# AC160 ----------------------------------------------------------------------


def test_ac160_stop_docker_asks_and_cancel_quits_nothing(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    ran: list[list[str]] = []
    monkeypatch.setattr(
        docker_engine, "_run", lambda cmd, **_: _record(ran, cmd, (0, "", ""))
    )
    result = _invoke(["stop", "--docker"], stdin="n\n")
    # The question names the other containers (test_stop_names_containers);
    # Docker lists none here, so it says so (operator 2026-12-15: list them).
    assert "No other containers are running. Quit Docker?" in result.output
    assert not any(c[:3] == ["docker", "desktop", "stop"] for c in ran)
    assert not any(c[:1] == ["osascript"] for c in ran)
    assert docker.compose_verbs() == []


@pytest.mark.parametrize("desktop_cli", [True, False])
def test_ac160_stop_docker_confirmed_stops_the_stack_before_docker(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, desktop_cli: bool
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")

    def engine(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[:3] == ["docker", "desktop", "--help"]:
            return (0, "", "") if desktop_cli else (1, "unknown command", "")
        return 0, "", ""

    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda cmd, **_: _record(docker.calls, cmd, engine(cmd)),
    )
    result = _invoke(["stop", "--docker"], stdin="y\n")
    assert result.exit_code == 0, result.output
    joined = [" ".join(c) for c in docker.calls]
    down = next(i for i, c in enumerate(joined) if c.endswith(" down"))
    quit_word = "docker desktop stop" if desktop_cli else "quit app"
    other_word = "quit app" if desktop_cli else "docker desktop stop"
    quit_ = next(i for i, c in enumerate(joined) if quit_word in c)
    assert down < quit_
    assert not any(other_word in c for c in joined)


def test_ac160_stop_docker_on_linux_shows_the_command(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "linux")
    ran: list[list[str]] = []
    monkeypatch.setattr(
        docker_engine, "_run", lambda cmd, **_: _record(ran, cmd, (0, "", ""))
    )
    result = _invoke(["stop", "--docker"], stdin="y\n")
    assert "sudo systemctl stop docker" in result.output
    assert not any("systemctl" in c for cmd in ran for c in cmd)


# AC161 / AC162 --------------------------------------------------------------


@pytest.fixture
def engine_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda cmd, **_: (
            (0, "", "27.3.1") if cmd[:2] == ["docker", "info"] else (0, "", "v2.29.7")
        ),
    )


def test_ac161_every_command_exists(docker: FakeDocker) -> None:
    names = set(cli_stack.stack_group.commands)
    assert {"start", "stop", "restart", "status", "logs", "reset"} <= names


def test_ac161_start_and_restart_run_compose(
    docker: FakeDocker, engine_up: None
) -> None:
    assert _invoke(["start"]).exit_code == 0
    assert _invoke(["restart"]).exit_code == 0
    assert docker.compose_verbs() == [["up", "-d"], ["restart"]]


def test_ac162_logs_names_the_service_and_caps_lines(
    docker: FakeDocker, engine_up: None
) -> None:
    docker.answers["logs"] = (0, "", "database system is ready to accept connections")
    result = _invoke(["logs", "database", "--lines", "50"])
    assert result.exit_code == 0, result.output
    assert docker.compose_verbs() == [
        ["logs", "--no-color", "--tail", "50", "postgres"]
    ]
    assert "ready to accept connections" in result.output
    _invoke(["logs", "events"])
    assert docker.compose_verbs()[-1] == [
        "logs",
        "--no-color",
        "--tail",
        "200",
        "redpanda",
    ]


def test_ac162_logs_with_docker_off_is_one_plain_line(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda *_, **__: (
            1,
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock.",
            "",
        ),
    )
    result = _invoke(["logs", "database"])
    assert result.exit_code != 0
    assert len([line for line in result.output.splitlines() if line.strip()]) == 1
    assert not any(leak in result.output for leak in LEAKS)


# AC163 ----------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["Reset\n", "\n", "no\n", "reset now\n"])
def test_ac163_reset_without_the_exact_word_removes_nothing(
    docker: FakeDocker, engine_up: None, answer: str
) -> None:
    result = _invoke(["reset"], stdin=answer)
    assert "cannot be undone" in result.output
    assert all(
        "-v" not in verbs and "--volumes" not in verbs
        for verbs in docker.compose_verbs()
    )


def test_ac163_reset_with_the_word_removes_only_the_stack_volumes(
    docker: FakeDocker, engine_up: None
) -> None:
    result = _invoke(["reset"], stdin="reset\n")
    assert result.exit_code == 0, result.output
    assert docker.compose_verbs() == [["down", "--volumes"]]
    assert all(cmd[:3] != ["docker", "volume", "rm"] for cmd in docker.calls)


def test_ac163_reset_yes_skips_the_question(
    docker: FakeDocker, engine_up: None
) -> None:
    result = _invoke(["reset", "--yes"])
    assert result.exit_code == 0, result.output
    assert docker.compose_verbs() == [["down", "--volumes"]]


# AC164 ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "verb"),
    [
        (["start"], "up"),
        (["stop"], "down"),
        (["restart"], "restart"),
        (["logs", "database"], "logs"),
        (["reset", "--yes"], "down"),
    ],
)
def test_ac164_a_failed_command_shows_one_plain_line_never_docker_text(
    docker: FakeDocker, engine_up: None, args: list[str], verb: str, tmp_path: Path
) -> None:
    docker.answers[" " + verb] = (1, DOCKER_TEXT, "")
    result = _invoke(args)
    assert result.exit_code != 0
    assert not any(leak in result.output for leak in LEAKS), result.output
    assert len([line for line in result.output.splitlines() if line.strip()]) == 1
    log = tmp_path / ".onex" / "logs" / "stack.log"
    assert log.exists()
    assert "EADDRINUSE" in log.read_text()


def test_ac164_docker_without_its_compose_part_says_so(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda cmd, **_: (
            (0, "", "27.3.1")
            if cmd[:2] == ["docker", "info"]
            else (1, "docker: 'compose' is not a docker command.", "")
        ),
    )
    result = _invoke(["start"])
    assert result.exit_code != 0
    assert "Docker Compose" in result.output
    assert "is not a docker command" not in result.output
    assert docker.compose_verbs() == []
