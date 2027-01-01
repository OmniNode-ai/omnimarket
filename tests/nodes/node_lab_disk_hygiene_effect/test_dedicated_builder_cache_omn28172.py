# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each running dedicated image builder is held to one declared cache size (OMN-28172).

The daemon's own prune never reaches a docker-container builder: 105 GB sat in an idle one on 2026-12-22.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.handlers.handler_lab_disk_hygiene import (
    HandlerLabDiskHygiene,
    LabDiskHygieneConfigurationError,
    load_deployment_overlay,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_deployment import (
    ModelLabDiskHygieneDeployment,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_request import (
    ModelLabDiskHygieneRequest,
)

pytestmark = pytest.mark.unit


class Docker:
    def __init__(self, names: str, ps_exit: int = 0) -> None:
        self.names, self.ps_exit = names, ps_exit
        self.calls: list[list[str]] = []

    def run(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        if argv[1] == "version":
            return subprocess.CompletedProcess(argv, 0, "29.8.1\n", "")
        if argv[1:3] == ["ps", "--filter"]:
            return subprocess.CompletedProcess(argv, self.ps_exit, self.names, "no")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def builder_prunes(self) -> list[list[str]]:
        return [c[3:] for c in self.calls if c[1:3] == ["buildx", "prune"]]


def _handle(tmp: Path, docker: Docker, cap: float | None = None, **kw: Any) -> Any:
    (tmp / "census.yaml").write_text("lanes: {}\n")
    return HandlerLabDiskHygiene(
        engine=HandlerDockerEngine(),
        overlay=ModelLabDiskHygieneDeployment("census.yaml", cap),
        run=docker.run,
        disk_free=lambda _: 1,
        which=lambda _: "docker",
    ).handle(ModelLabDiskHygieneRequest(tmp, **kw))


def test_dedicated_builder_cache_is_held_to_the_default(tmp_path: Path) -> None:
    docker = Docker(
        "buildx_buildkit_lane-mem12g0\nbuildx_buildkit_ci0\nbuildx_buildkit_ci1\n"
    )
    result = _handle(tmp_path, docker)
    assert docker.builder_prunes() == [
        ["--builder", "ci", "-af", "--max-used-space", "50gb"],
        ["--builder", "lane-mem12g", "-af", "--max-used-space", "50gb"],
    ]
    assert "builder_cache:lane-mem12g" in {step.step for step in result.steps}
    assert result.errors == ()


def test_dedicated_builder_cache_takes_the_overlay_value(tmp_path: Path) -> None:
    docker = Docker("buildx_buildkit_ci0\n")
    _handle(tmp_path, docker, cap=37)
    assert docker.builder_prunes()[0][-1] == "37gb"


def test_dedicated_builder_cache_dry_run_and_no_builder_prune_nothing(
    tmp_path: Path,
) -> None:
    dry, none = Docker("buildx_buildkit_ci0\n"), Docker("some-buildx_buildkit_x0\n")
    _handle(tmp_path, dry, dry_run=True)
    _handle(tmp_path, none)
    assert (dry.builder_prunes(), none.builder_prunes()) == ([], [])


def test_unread_builders_are_an_error_not_a_clean_pass(tmp_path: Path) -> None:
    result = _handle(tmp_path, Docker("", ps_exit=1))
    assert any("builders unread" in error for error in result.errors)


@pytest.mark.parametrize("value", ["0", "-1", "true", "lots"])
def test_an_overlay_cap_that_is_not_a_size_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        f"census_path: c.yaml\ndedicated_builder_cache_max_gb: {value}\n"
    )
    monkeypatch.setenv("OMNIMARKET_LAB_DISK_HYGIENE_OVERLAY", str(overlay))
    with pytest.raises(LabDiskHygieneConfigurationError):
        load_deployment_overlay()
