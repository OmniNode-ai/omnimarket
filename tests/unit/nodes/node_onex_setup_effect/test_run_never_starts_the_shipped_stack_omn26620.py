# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A test run never starts or changes the shipped ``onex-self-hosted`` stack (OMN-26620).

Failure mode: a test pressed Start on the Docker page with nothing faked, so the run made a
real ``docker compose -f <shipped compose.yaml> up -d`` on the machine that ran it. On a lab
host that left a broker and a database running, with ``restart: unless-stopped``.

A review on 2026-12-28 found more, each a test below:

- the guard knew the stack by a few words, so ``docker volume rm onex-postgres-data`` (the
  stack's data), a copy of its compose file, ``docker exec`` and ``docker system prune`` got
  through: now only commands that read are let through;
- a test that gives itself or a child another PATH lost the guard without a word;
- Docker Desktop is also started and quit by ``open`` and ``osascript``.

Nothing here reaches a real Docker: the test stops before any call when the guard is absent,
and with the guard the program behind it is a stand-in that records what it was given.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_infra.nodes.node_setup_local_provision_effect.handlers.handler_local_provision import (
    compose_base_command,
    run_compose,
)

from omnimarket.nodes.node_onex_setup_effect import cli_stack
from tests.shipped_stack_guard import ShippedStackGuard

pytestmark = pytest.mark.unit


def _stand_in(folder: Path) -> tuple[Path, Path]:
    """A program that stands where the real docker would, and records its arguments."""
    record = folder / "reached.log"
    program = folder / "stand-in-docker"
    program.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{record}"\n', encoding="utf-8"
    )
    program.chmod(0o755)
    return program, record


@pytest.mark.parametrize(
    "verb",
    [
        ["up", "-d"],
        ["create"],
        ["run", "redpanda"],
        ["start"],
        ["restart"],
        ["stop"],
        ["down"],
        ["down", "--volumes"],
        ["rm", "--force"],
        ["kill"],
        ["pause"],
        ["unpause"],
        ["scale", "redpanda=0"],
    ],
)
async def test_a_state_change_of_the_shipped_stack_is_refused(
    verb: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    shipped_stack_guard.require_first_on_path(shutil.which("docker"))
    program, record = _stand_in(tmp_path)
    monkeypatch.setenv(shipped_stack_guard.real_docker_env, str(program))

    code, err, _out = await run_compose(
        [*compose_base_command(cli_stack.COMPOSE_FILE, None), *verb]
    )

    assert code != 0
    assert "never starts or changes the shipped" in err
    assert not record.exists(), "the refused command reached docker"
    refused = shipped_stack_guard.take_refusals()
    assert len(refused) == 1
    assert refused[0].endswith(" ".join(verb))


@pytest.mark.parametrize(
    "arguments",
    [
        ["--context", "default", "compose", "-f", "{shipped}", "up", "-d"],
        ["compose", "-p", "onex-self-hosted", "up", "-d"],
        ["compose", "--project-name=onex-self-hosted", "up", "-d"],
        ["stop", "onex-self-hosted-redpanda-1"],
        ["rm", "-f", "onex-self-hosted-postgres-1"],
        ["volume", "rm", "onex-self-hosted_pgdata"],
        ["desktop", "stop"],
        ["desktop", "start"],
        ["volume", "rm", "onex-postgres-data"],
        ["volume", "rm", "-f", "onex-redpanda-data"],
        ["compose", "-f", "compose.yaml", "up", "-d"],
        ["compose", "--project-directory", "stack", "down"],
        ["compose", "-f", "{shipped}", "exec", "postgres", "dropdb", "onex"],
        ["compose", "-f", "{shipped}", "pull"],
        ["exec", "onex-self-hosted-postgres-1", "dropdb", "onex"],
        ["stop", "3f2a9c1b77de"],
        ["system", "prune", "-af", "--volumes"],
        ["volume", "prune", "-f"],
        ["context", "use", "default"],
        ["--host", "ps", "stop", "x"],
        ["compose", "-p", "ps", "down"],
        ["a-command-of-tomorrow"],
        [],
    ],
)
async def test_other_ways_to_change_the_stack_or_docker_are_refused(
    arguments: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    shipped_stack_guard.require_first_on_path(shutil.which("docker"))
    program, record = _stand_in(tmp_path)
    monkeypatch.setenv(shipped_stack_guard.real_docker_env, str(program))
    given = [part.format(shipped=cli_stack.COMPOSE_FILE) for part in arguments]

    code, _err, _out = await run_compose(["docker", *given])

    assert code != 0
    assert not record.exists(), "the refused command reached docker"
    assert shipped_stack_guard.take_refusals() == [" ".join(given)]


@pytest.mark.parametrize(
    "arguments",
    [
        ["compose", "-f", "{shipped}", "ps", "--all"],
        ["compose", "-f", "{shipped}", "logs", "--tail", "20", "postgres"],
        ["compose", "version"],
        ["--context", "default", "compose", "-p", "up", "ps"],
        ["ps", "--filter", "name=onex-self-hosted-redpanda-1"],
        ["volume", "ls"],
        ["desktop", "status"],
        ["desktop", "--help"],
        ["info", "--format", "{{{{.ServerVersion}}}}"],
        ["--version"],
    ],
)
async def test_a_command_that_only_reads_passes_through(
    arguments: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    shipped_stack_guard.require_first_on_path(shutil.which("docker"))
    program, record = _stand_in(tmp_path)
    monkeypatch.setenv(shipped_stack_guard.real_docker_env, str(program))
    given = [part.format(shipped=cli_stack.COMPOSE_FILE) for part in arguments]

    code, err, _out = await run_compose(["docker", *given])

    assert code == 0, err
    assert record.read_text(encoding="utf-8").strip() == " ".join(given)
    assert shipped_stack_guard.take_refusals() == []


def _machine(folder: Path, name: str, guard: ShippedStackGuard) -> tuple[Path, Path]:
    """A folder that stands for /usr/bin of the computer, holding the real ``name``."""
    machine = folder / "machine"
    machine.mkdir()
    record = folder / "reached.log"
    program = machine / name
    program.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{record}"\n', encoding="utf-8"
    )
    program.chmod(0o755)
    guard.write({**guard.real, name: program})
    return machine, record


_STOP = ["stop", "onex-self-hosted-redpanda-1"]


@pytest.mark.parametrize(
    "way", ["own PATH", "PATH of a child", "whole path", "grandchild"]
)
def test_a_test_that_replaces_path_keeps_the_guard(
    way: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    machine, record = _machine(tmp_path, "docker", shipped_stack_guard)
    path = f"{machine}{os.pathsep}/usr/bin{os.pathsep}/bin"
    if way == "own PATH":
        monkeypatch.setenv("PATH", path)
        done = subprocess.run(["docker", *_STOP], capture_output=True, check=False)
    elif way == "PATH of a child":
        done = subprocess.run(
            ["docker", *_STOP], env={"PATH": path}, capture_output=True, check=False
        )
    elif way == "whole path":
        done = subprocess.run(
            [str(machine / "docker"), *_STOP], capture_output=True, check=False
        )
    else:
        code = f"import subprocess,sys; sys.exit(subprocess.run({['docker', *_STOP]!r}).returncode)"
        done = subprocess.run(
            [sys.executable, "-c", code],
            env={"PATH": path},
            capture_output=True,
            check=False,
        )

    assert not record.exists(), "the refused command reached docker"
    assert done.returncode != 0
    assert shipped_stack_guard.take_refusals() == [" ".join(_STOP)]


def test_a_docker_that_a_test_made_itself_is_left_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    own = tmp_path / "own"
    own.mkdir()
    (own / "docker").write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
    (own / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", str(own), prepend=os.pathsep)

    done = subprocess.run(["docker", *_STOP], check=False)

    assert done.returncode == 7
    assert shipped_stack_guard.take_refusals() == []


@pytest.mark.parametrize("name", ["docker", "open"])
def test_a_test_s_own_program_on_its_own_path_is_the_one_that_runs(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    """The real programs stand behind it on the same PATH, as /usr/bin does."""
    machine, record = _machine(tmp_path, "docker", shipped_stack_guard)
    shutil.copy(machine / "docker", machine / "open")
    shipped_stack_guard.write(
        {"docker": machine / "docker", "open": machine / "open", "osascript": None}
    )
    own = tmp_path / "own"
    own.mkdir()
    (own / name).write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
    (own / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{own}{os.pathsep}{machine}{os.pathsep}/bin")

    done = subprocess.run([name, "stop", "x"], capture_output=True, check=False)

    assert done.returncode == 7
    assert not record.exists()
    assert shipped_stack_guard.take_refusals() == []


@pytest.mark.parametrize(
    ("name", "arguments", "refused"),
    [
        ("open", ["-a", "Docker"], True),
        ("open", ["-a", "docker"], True),
        ("open", ["/Applications/Docker.app"], True),
        ("osascript", ["-e", 'quit app "Docker"'], True),
        ("osascript", ["-e", 'tell application "docker" to quit'], True),
        ("open", ["https://example.test"], False),
        ("osascript", ["-e", 'display notification "Docker stack started"'], False),
    ],
)
def test_docker_desktop_is_not_started_or_quit_by_another_program(
    name: str,
    arguments: list[str],
    refused: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    machine, record = _machine(tmp_path, name, shipped_stack_guard)
    monkeypatch.setenv("PATH", f"{machine}{os.pathsep}/usr/bin{os.pathsep}/bin")

    done = subprocess.run([name, *arguments], capture_output=True, check=False)

    assert (done.returncode != 0) is refused
    assert record.exists() is not refused
    assert bool(shipped_stack_guard.take_refusals()) is refused
