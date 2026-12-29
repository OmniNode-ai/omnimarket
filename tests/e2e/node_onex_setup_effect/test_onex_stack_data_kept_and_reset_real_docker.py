# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real Docker proof of AC158 and AC163 (OMN-26620): stop keeps the data, reset removes it.

The shipped ``stack/compose.yaml`` is copied under a project name of its own
(``onex-e2e-<random>``) with free ports and its two named volumes renamed after that project;
``cli_stack.COMPOSE_FILE`` is pointed at the copy, so ``onex stack`` runs unchanged against
it. The default ``onex-self-hosted`` project is never named, also when the shell names it. A
second compose project with its own volume proves reset removes only the stack's volumes.
Everything the test created is removed in ``finally``. ``ONEX_E2E_COMPOSE_SOURCE`` points the
copy at another compose file (the red run uses one with the volume lines removed).
"""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_stack

_SHIPPED = Path(cli_stack.__file__).parent / "stack" / "compose.yaml"
_SOURCE = Path(os.environ.get("ONEX_E2E_COMPOSE_SOURCE") or _SHIPPED)


def _docker(*args: str, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def _docker_answers() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return _docker("info", timeout=20).returncode == 0
    except subprocess.TimeoutExpired:
        return False


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _docker_answers(), reason="no Docker engine answers"),
]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _volumes(project: str) -> set[str]:
    listed = _docker(
        "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"
    )
    return set(listed.stdout.split())


def _named_volumes(project: str) -> set[str]:
    return _volumes(project) & {f"{project}-postgres-data", f"{project}-redpanda-data"}


def _project_compose(project: str, directory: Path) -> Path:
    """The shipped stack under ``project``: own name, free ports, own volume names."""
    doc = yaml.safe_load(_SOURCE.read_text(encoding="utf-8"))
    doc["name"] = project
    doc["services"]["postgres"]["ports"] = [f"127.0.0.1:{_free_port()}:5432"]
    doc["services"]["redpanda"]["ports"] = [f"127.0.0.1:{_free_port()}:9092"]
    for key, volume in (doc.get("volumes") or {}).items():
        volume["name"] = f"{project}-{key.removeprefix('onex-')}"
    target = directory / "compose.yaml"
    target.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return target


def _psql(compose: Path, project: str, sql: str) -> str:
    done = _docker(
        "compose", "-p", project, "-f", str(compose),
        "exec", "-T", "postgres", "psql", "-U", "onex", "-d", "onex", "-tA", "-c", sql,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _wait_for_postgres(compose: Path, project: str) -> None:
    # pg_isready also answers from initdb's temporary server, before the onex
    # database exists; only a query against that database means the stack is up.
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        ready = _docker(
            "compose", "-p", project, "-f", str(compose),
            "exec", "-T", "postgres", "psql", "-U", "onex", "-d", "onex", "-tA", "-c", "SELECT 1",
        )  # fmt: skip
        if ready.returncode == 0:
            return
        time.sleep(1)
    pytest.fail("the test project's postgres did not become ready in 90 s")


def test_stop_keeps_the_data_and_reset_removes_only_the_stacks_volumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # It would win over the name in the compose files, and `onex stack` gives no other.
    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
    suffix = secrets.token_hex(4)
    project = f"onex-e2e-{suffix}"
    other = f"onex-e2e-other-{suffix}"
    assert project != "onex-self-hosted"
    compose = _project_compose(project, tmp_path)
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other_compose = other_dir / "compose.yaml"
    other_volume = f"{other}-keep"
    other_compose.write_text(
        yaml.safe_dump(
            {
                "name": other,
                "services": {
                    "idle": {
                        "image": "postgres:16-alpine",
                        "volumes": [f"{other_volume}:/data"],
                    }
                },
                "volumes": {other_volume: {"name": other_volume}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli_stack, "COMPOSE_FILE", compose)
    monkeypatch.setattr(
        cli_stack, "_log", lambda *_args: None
    )  # keep the real log clean
    runner = CliRunner()

    def onex(*args: str) -> str:
        result = runner.invoke(cli_stack.stack_group, list(args))
        assert result.exit_code == 0, f"onex stack {' '.join(args)}: {result.output}"
        return result.output

    try:
        # AC158: a row written before stop is there after start.
        onex("start")
        _wait_for_postgres(compose, project)
        _psql(compose, project, "CREATE TABLE e2e_kept (note text)")
        _psql(compose, project, "INSERT INTO e2e_kept VALUES ('before stop')")
        onex("stop")
        assert (
            _docker(
                "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"
            ).stdout.strip()
            == ""
        )
        onex("start")
        _wait_for_postgres(compose, project)
        assert _psql(compose, project, "SELECT note FROM e2e_kept") == "before stop"

        # AC163: reset removes this project's two volumes and no other project's.
        made = _docker("compose", "-f", str(other_compose), "up", "--no-start")
        assert made.returncode == 0, made.stderr
        assert other_volume in _volumes(other)
        assert _named_volumes(project) == {
            f"{project}-postgres-data",
            f"{project}-redpanda-data",
        }, "the stack did not create its two named volumes"
        onex("reset", "--yes")
        assert _named_volumes(project) == set(), "reset left the stack's volumes"
        assert other_volume in _volumes(other), "reset removed another project's volume"
    finally:
        for name, file in ((project, compose), (other, other_compose)):
            _docker(
                "compose",
                "-p",
                name,
                "-f",
                str(file),
                "down",
                "--volumes",
                "--remove-orphans",
            )
