# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation nightlies fail fast when no arch-amd64 runner is online (OMN-25384).

A job queued for a runner label nobody carries holds its concurrency group, so a
run sat queued for 24 hours with cancel-in-progress false. Each arch-amd64
delegation nightly now cancels in progress and starts with a job that fails when
no online runner carries the label. The job's own script is run here against
fixture runner lists with a stub ``gh``.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = {
    "delegation-regression-nightly.yml": "golden-tasks",
    "delegation-rung-eval-nightly.yml": "rung-eval",
    "delegation-terminal-join-daily.yml": "terminal-join",
}


def _doc(name: str) -> dict[str, object]:
    loaded = yaml.safe_load((REPO_ROOT / ".github/workflows" / name).read_text("utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _script(name: str) -> str:
    steps = _doc(name)["jobs"]["runner-available"]["steps"]  # type: ignore[index]
    return str(steps[0]["run"])


def _run(name: str, runners: list[dict[str, object]], tmp: Path) -> int:
    fixture = tmp / "runners.json"
    fixture.write_text(
        "\n".join(json.dumps(r) for r in runners) + "\n", encoding="utf-8"
    )
    stub = tmp / "bin" / "gh"
    stub.parent.mkdir()
    stub.write_text(f"#!/bin/sh\ncat '{fixture}'\n", encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    env = {
        **os.environ,
        "PATH": f"{stub.parent}:{os.environ['PATH']}",
        "RUNNER_ORG": "o",
    }
    return subprocess.run(
        ["bash", "-c", _script(name)], env=env, capture_output=True, text=True
    ).returncode


def _runner(status: str, *labels: str) -> dict[str, object]:
    return {"status": status, "labels": [{"name": n} for n in labels]}


@pytest.mark.parametrize(("name", "job"), WORKFLOWS.items())
def test_workflow_shape(name: str, job: str) -> None:
    doc = _doc(name)
    assert doc["concurrency"]["cancel-in-progress"] is True  # type: ignore[index]
    jobs = doc["jobs"]
    assert next(iter(jobs)) == "runner-available"  # type: ignore[call-overload]
    assert jobs["runner-available"]["runs-on"] == "ubuntu-latest"  # type: ignore[index]
    assert jobs[job]["needs"] == "runner-available"  # type: ignore[index]


@pytest.mark.parametrize("name", WORKFLOWS)
def test_passes_with_an_online_arch_amd64_runner(name: str, tmp_path: Path) -> None:
    good = [_runner("online", "self-hosted", "omnibase-ci", "arch-amd64")]
    assert _run(name, good, tmp_path) == 0


@pytest.mark.parametrize("name", WORKFLOWS)
def test_fails_when_no_arch_amd64_runner_is_online(name: str, tmp_path: Path) -> None:
    bad = [
        _runner("offline", "self-hosted", "omnibase-ci", "arch-amd64"),
        _runner("online", "self-hosted", "omnibase-ci", "h203-light"),
    ]
    assert _run(name, bad, tmp_path) == 1


@pytest.mark.parametrize("name", WORKFLOWS)
def test_fails_with_no_runners(name: str, tmp_path: Path) -> None:
    assert _run(name, [], tmp_path) == 1
