# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A test run never starts or changes the shipped ``onex-self-hosted`` stack (OMN-26620).

Failure mode: a test pressed Start on the Docker page with nothing faked, so the run made a
real ``docker compose -f <shipped compose.yaml> up -d`` on the machine that ran it. On a lab
host that left a broker and a database running, with ``restart: unless-stopped``.

Nothing here reaches a real Docker: the test stops before any call when the guard is absent,
and with the guard the program behind it is a stand-in that records what it was given.
"""

from __future__ import annotations

import shutil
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
        ["compose", "-p", "onex-e2e-1a2b", "-f", "{tmp}/compose.yaml", "up", "-d"],
        ["compose", "-f", "{shipped}", "ps", "--all"],
        ["ps", "--filter", "name=onex-self-hosted-redpanda-1"],
        ["stop", "another-container"],
        ["desktop", "status"],
        ["info"],
    ],
)
async def test_every_other_docker_command_passes_through(
    arguments: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    shipped_stack_guard.require_first_on_path(shutil.which("docker"))
    program, record = _stand_in(tmp_path)
    monkeypatch.setenv(shipped_stack_guard.real_docker_env, str(program))
    given = [
        part.format(tmp=tmp_path, shipped=cli_stack.COMPOSE_FILE) for part in arguments
    ]

    code, err, _out = await run_compose(["docker", *given])

    assert code == 0, err
    assert record.read_text(encoding="utf-8").strip() == " ".join(given)
    assert shipped_stack_guard.take_refusals() == []
