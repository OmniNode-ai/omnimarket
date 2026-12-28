# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167 AC115: a lab lane's test container uses the shared package store, is removed, installs outside its layer."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_lane_container_run_compute.handlers.handler_lane_container_run import (
    HandlerLaneContainerRun,
)
from omnimarket.nodes.node_lane_container_run_compute.models.model_lane_container_run import (
    ModelLaneContainerRunRequest,
    ModelLaneContainerRunVerdict,
)

pytestmark = pytest.mark.unit

STORE = "/data/store/uv"
ADDED = ("--rm", "--volume", f"{STORE}:{STORE}", "--env", f"UV_CACHE_DIR={STORE}")


def judge(
    *argv: str, store: str = STORE, mounts: tuple[str, ...] = (), workdir: str = ""
) -> ModelLaneContainerRunVerdict:
    return HandlerLaneContainerRun().handle(
        ModelLaneContainerRunRequest(
            argv=argv,
            shared_store=store,
            container_mounts=mounts,
            container_workdir=workdir,
        )
    )


@pytest.mark.parametrize(
    "head",
    [
        ("run",),
        ("create",),
        ("container", "run"),
        ("--context", "lab", "run"),
        ("run", "-it", "--name", "t1", "-eA=b", "-v/src:/src", "--network=host"),
        ("run", "--rm=false", "-w", "/src", "--entrypoint", "pytest"),
    ],
)
def test_a_test_container_mounts_the_store_and_is_removed(
    head: tuple[str, ...],
) -> None:
    verdict = judge(*head, "python:3.12", "pytest", "-q")

    assert verdict.refusal == ""
    assert verdict.argv == (*head, *ADDED, "python:3.12", "pytest", "-q")


def test_the_added_options_stay_before_an_option_terminator() -> None:
    assert judge("run", "--", "python:3.12").argv == (
        "run",
        *ADDED,
        "--",
        "python:3.12",
    )


def test_a_store_already_mounted_is_not_mounted_twice() -> None:
    verdict = judge("run", "-v", f"{STORE}:{STORE}", "img")

    assert verdict.argv.count("--volume") == 0
    assert verdict.argv[-4:] == ("--rm", "--env", f"UV_CACHE_DIR={STORE}", "img")


@pytest.mark.parametrize(
    "command",
    [
        ("pip", "install", "pytest"),
        ("python", "-m", "pip", "install", "-r", "req.txt"),
        ("uv", "pip", "install", "--system", "pytest"),
        ("uv", "sync", "--all-extras"),
        ("uv", "run", "pytest"),
        ("uv", "tool", "install", "ruff"),
        ("apt-get", "-y", "install", "git"),
        ("apk", "add", "git"),
        ("npm", "ci"),
        ("bash", "-lc", "cd /opt && uv sync && uv run pytest"),
        ("sh", "-c", "apt-get update; apt-get install -y git"),
        ("env", "FOO=1", "pip3", "install", "x"),
    ],
)
def test_an_install_into_the_containers_own_layer_is_refused_by_name(
    command: tuple[str, ...],
) -> None:
    verdict = judge("run", "-v", "/lane/src:/src", "python:3.12", *command)

    assert verdict.refusal.startswith("CONTAINER-LAYER-INSTALL:")


@pytest.mark.parametrize(
    "tail",
    [
        ("-w", "/src", "img", "uv", "sync"),
        ("-e", "UV_PROJECT_ENVIRONMENT=/env/v", "img", "uv", "run", "pytest"),
        (
            "--mount",
            "type=bind,source=/lane/e,target=/env",
            "img",
            "/env/bin/pip",
            "install",
            "x",
        ),
        ("img", "pip", "install", "--target", "/env/site", "x"),
        ("--tmpfs", "/scratch", "img", "bash", "-c", "cd /scratch && npm install"),
        ("img", "uv", "run", "--no-sync", "pytest"),
        ("img", "pip", "list"),
    ],
)
def test_an_install_outside_the_layer_runs(tail: tuple[str, ...]) -> None:
    verdict = judge("run", "-v", "/lane/src:/src", "-v", "/lane/env:/env", *tail)

    assert verdict.refusal == ""


def test_exec_is_judged_by_the_running_containers_mounts() -> None:
    argv = ("exec", "t1", "uv", "sync")

    assert judge(*argv).refusal.startswith("CONTAINER-LAYER-INSTALL:")
    allowed = judge(*argv, mounts=("/src",), workdir="/src")
    assert (allowed.refusal, allowed.argv) == ("", argv)


@pytest.mark.parametrize(
    ("argv", "store", "name"),
    [
        (("run", "--restart", "always", "img"), STORE, "CONTAINER-NOT-REMOVED:"),
        (("run", "img"), "", "CONTAINER-NO-SHARED-STORE:"),
        (
            ("run", "-v", f"/elsewhere:{STORE}", "img"),
            STORE,
            "CONTAINER-STORE-SHADOWED:",
        ),
    ],
)
def test_a_container_that_cannot_meet_the_rule_is_refused_by_name(
    argv: tuple[str, ...], store: str, name: str
) -> None:
    assert judge(*argv, store=store).refusal.startswith(name)


@pytest.mark.parametrize(
    "argv", [("ps", "-a"), ("compose", "up", "-d"), ("build", "."), ("rm", "-f", "run")]
)
def test_other_docker_commands_are_unchanged(argv: tuple[str, ...]) -> None:
    verdict = judge(*argv, store="")

    assert (verdict.refusal, verdict.argv) == ("", argv)


def test_the_node_runs_by_name_and_returns_the_refusal(tmp_path: Path) -> None:
    request = ModelLaneContainerRunRequest(
        argv=("run", "img", "pip", "install", "x"), shared_store=STORE
    )
    source = tmp_path / "request.json"
    source.write_text(request.model_dump_json(), encoding="utf-8")
    command = [
        sys.executable,
        "-m",
        "omnibase_core.cli.cli_commands",
        "node",
        "node_lane_container_run_compute",
    ]

    done = subprocess.run(
        [*command, "--input", str(source)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        cwd=tmp_path,
    )

    assert done.returncode == 0, done.stderr
    written = (tmp_path / ".onex_state" / "workflow_result.json").read_text(
        encoding="utf-8"
    )
    assert "CONTAINER-LAYER-INSTALL:" in written
