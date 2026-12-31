# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167 -- a test stack started by a lab job ends with its job.

A container is run by the docker daemon, not by the unit's process group, so
ending a unit's processes leaves its compose stack up. These tests run real
units through the real runner over a ``docker`` stand-in that keeps containers
in a file, and read what is still running afterwards.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_lab_work_unit_effect import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit

_UNIT = "lw-0123456789abcdef"
_PROJECT = f"lab-{_UNIT}"
_SSH_GONE = "20261223T232345Z-79282-451119"
_SSH_CLIENT_KILLED = "20261224T010101Z-100-abc123"
_SSH_LIVE = "20261224T020202Z-200-def456"

_FAKE_DOCKER = """\
import json, os, sys
state = os.environ["FAKE_DOCKER_STATE"]
with open(state, encoding="utf-8") as handle:
    data = json.load(handle)
args = sys.argv[1:]
data["calls"].append(args)
if args[:1] == ["ps"]:
    for row in data["containers"]:
        if row["running"]:
            print("|".join((row["id"], row["project"], row["working_dir"])))
elif args[:2] == ["compose", "up"]:
    project = os.environ.get("COMPOSE_PROJECT_NAME") or os.path.basename(os.getcwd())
    data["containers"].append(
        {"id": "unit-db", "project": project, "working_dir": os.getcwd(), "running": True}
    )
elif args[:1] == ["stop"]:
    for row in data["containers"]:
        if row["id"] in args:
            row["running"] = False
else:
    raise SystemExit(f"unexpected docker call: {args}")
with open(state, "w", encoding="utf-8") as handle:
    json.dump(data, handle)
"""


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


class _World:
    def __init__(self, root: Path, sha: str, docker: Path, state: Path) -> None:
        self.root, self.sha, self.docker, self.state = root, sha, docker, state

    def add(self, ident: str, project: str, working_dir: str) -> None:
        data = json.loads(self.state.read_text(encoding="utf-8"))
        data["containers"].append(
            {
                "id": ident,
                "project": project,
                "working_dir": working_dir,
                "running": True,
            }
        )
        self.state.write_text(json.dumps(data), encoding="utf-8")

    def running(self) -> set[str]:
        data = json.loads(self.state.read_text(encoding="utf-8"))
        return {row["id"] for row in data["containers"] if row["running"]}

    def containers(self) -> list[dict[str, str]]:
        return list(json.loads(self.state.read_text(encoding="utf-8"))["containers"])

    def verbs(self) -> set[str]:
        data = json.loads(self.state.read_text(encoding="utf-8"))
        return {
            " ".join(call[:2]) if call[0] == "compose" else call[0]
            for call in data["calls"]
        }

    async def run(
        self, script: str, timeout_seconds: int = 60
    ) -> ModelLabWorkUnitReceipt:
        request = ModelLabWorkUnitRequest.model_validate(
            {
                "work_unit_id": _UNIT,
                "target_host": "h1",
                "repo": "OmniNode-ai/demo",
                "commit_sha": self.sha,
                "argv": ["python3", "-c", script],
                "timeout_seconds": timeout_seconds,
                "lane": "test-lane",
            }
        )
        handler = HandlerLabWorkUnitEffect(
            "h1",
            LocalShellLabWorkExecutor(
                self.root / "work", url_base=f"file://{self.root / 'origin'}"
            ),
            stack_docker=str(self.docker),
        )
        return await handler.handle(request)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    origin = tmp_path / "origin" / "OmniNode-ai" / "demo"
    origin.mkdir(parents=True)
    _git("init", "-q", cwd=origin)
    (origin / "base.py").write_text("BASE = 1\n")
    _git("add", "base.py", cwd=origin)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x", cwd=origin)
    (origin.parent / "demo.git").symlink_to(origin / ".git")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(f"#!{sys.executable}\n{_FAKE_DOCKER}", encoding="utf-8")
    docker.chmod(0o755)
    state = tmp_path / "docker.json"
    state.write_text(json.dumps({"containers": [], "calls": []}), encoding="utf-8")
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return _World(tmp_path, _git("rev-parse", "HEAD", cwd=origin), docker, state)


@pytest.fixture
def live_process() -> Iterator[None]:
    """A process of an ssh run that is still going."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        env={**os.environ, "LAB_RUN_ID": _SSH_LIVE},
    )
    yield
    process.kill()
    process.wait()


_UP = "import subprocess; subprocess.run(['docker', 'compose', 'up'], check=True)"


@pytest.mark.parametrize(
    ("ending", "timeout_seconds", "status"),
    [
        ("", 60, EnumLabWorkUnitStatus.COMPLETED),
        ("; raise SystemExit(1)", 60, EnumLabWorkUnitStatus.COMPLETED),
        (
            "; import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
            60,
            EnumLabWorkUnitStatus.COMPLETED,
        ),
        ("; import time; time.sleep(120)", 3, EnumLabWorkUnitStatus.TIMED_OUT),
    ],
    ids=["finished", "failed", "killed", "time-limit"],
)
async def test_stack_ends_with_its_job(
    world: _World, ending: str, timeout_seconds: int, status: EnumLabWorkUnitStatus
) -> None:
    receipt = await world.run(_UP + ending, timeout_seconds)

    assert receipt.status is status
    started = world.containers()
    assert [row["project"] for row in started] == [_PROJECT]
    assert world.running() == set()
    assert "stopped 1 container" in receipt.detail


async def test_stack_ends_with_its_job_when_the_run_is_gone(
    world: _World, live_process: None
) -> None:
    """Stacks of runs that are over are stopped when the next unit ends."""
    runs = world.root / "other-root" / "runs"
    for name in (_SSH_CLIENT_KILLED, _SSH_LIVE, "a-lane-folder"):
        (runs / name).mkdir(parents=True)
    world.add("gone", f"lab-{_SSH_GONE}".lower(), f"{runs / _SSH_GONE}/stack")
    world.add("own-name", "setup", f"{runs / _SSH_GONE}/e2e")
    world.add("client-killed", "redpanda", f"{runs / _SSH_CLIENT_KILLED}/t")
    world.add("temp-compose", f"lab-{_SSH_GONE}".lower(), "/nonexistent/pytest-0")
    world.add("live", f"lab-{_SSH_LIVE}".lower(), f"{runs / _SSH_LIVE}")
    world.add("lane-folder", "lab-notes", f"{runs / 'a-lane-folder'}")
    world.add("declared-lane", "omnibase-infra", f"{runs / _SSH_GONE}/docker")
    world.add("unrelated", "ci-runner", "/srv/runners/docker")

    receipt = await world.run("pass")

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED
    assert world.running() == {"live", "lane-folder", "declared-lane", "unrelated"}
    # Stopped only: no container, volume or network of any run is removed.
    assert world.verbs() == {"ps", "stop"}


async def test_stack_ends_with_its_job_and_a_docker_that_fails_keeps_the_result(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    """A host whose daemon cannot be read still returns the unit's own result."""
    world.docker.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")

    receipt = await world.run("pass")

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED
    assert receipt.exit_code == 0
    assert "test stack" not in receipt.detail
    assert "lab run stacks not read: exit 1" in caplog.text
