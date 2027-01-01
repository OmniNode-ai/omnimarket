# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab cluster's image store is held to a declared size (OMN-28184).

``FSINFO`` is what ``crictl imagefsinfo`` printed on 2026-12-22 on a host whose store held 264 images, 24 of them in use.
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
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_deployment import (
    ModelLabDiskHygieneDeployment,
)
from omnimarket.nodes.node_lab_disk_hygiene_effect.models.model_lab_disk_hygiene_request import (
    ModelLabDiskHygieneRequest,
)

pytestmark = pytest.mark.unit

FSINFO = """{"status": {"containerFilesystems": [], "imageFilesystems": [{
  "timestamp": "1797970800000000000",
  "fsId": {"mountpoint": "/var/lib/rancher/k3s/agent/containerd/io.containerd.snapshotter.v1.overlayfs"},
  "usedBytes": {"value": "121373433856"}, "inodesUsed": {"value": "2816512"}}]}}"""
PRUNE = ["sudo", "-n", "k3s", "crictl", "rmi", "--prune"]


class _Host:
    def __init__(
        self, fsinfo: str = FSINFO, code: int = 0, prune_code: int = 0
    ) -> None:
        self.fsinfo, self.code, self.prune_code = fsinfo, code, prune_code
        self.calls: list[list[str]] = []

    def run(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        if argv[-1] == "imagefsinfo":
            return subprocess.CompletedProcess(argv, self.code, self.fsinfo, "fatal")
        if argv == PRUNE:
            return subprocess.CompletedProcess(argv, self.prune_code, "", "refused")
        out = "29.8.1\n" if argv[1] == "version" else ""
        return subprocess.CompletedProcess(argv, 0, out, "")


def _handle(
    tmp: Path, host: _Host, cap: float | None = None, k3s: bool = True, **request: Any
) -> Any:
    (tmp / "census.yaml").write_text("lanes: {}\n")
    return HandlerLabDiskHygiene(
        engine=HandlerDockerEngine(),
        overlay=ModelLabDiskHygieneDeployment(
            "census.yaml", cluster_image_store_max_gb=cap
        ),
        run=host.run,
        disk_free=lambda _: 1,
        which=lambda name: name if k3s or name != "k3s" else None,
    ).handle(ModelLabDiskHygieneRequest(tmp, **request))


def test_cluster_image_store_over_its_size_is_pruned_of_unused_images(
    tmp_path: Path,
) -> None:
    host = _Host()
    result = _handle(tmp_path, host)
    # --prune is what spares the images a container uses; no image is named and none is forced.
    assert [c for c in host.calls if "rmi" in c] == [PRUNE]
    detail = {step.step: step.detail for step in result.steps}
    assert detail["cluster_image_store"] == "121.4 GB used"
    assert result.errors == ()


@pytest.mark.parametrize(
    ("host", "kwargs"),
    [
        (_Host(), {"cap": 130}),
        (_Host(), {"dry_run": True}),
        (_Host(), {"k3s": False}),
        # The agent was taken out of this host and its program stayed.
        (_Host(fsinfo="", code=1), {}),
        (_Host(fsinfo="{}"), {}),
    ],
    ids=["under-its-size", "dry-run", "no-cluster", "no-agent", "unknown-answer"],
)
def test_cluster_image_store_is_left_alone(
    tmp_path: Path, host: _Host, kwargs: dict[str, Any]
) -> None:
    result = _handle(tmp_path, host, **kwargs)
    assert not [c for c in host.calls if "rmi" in c]
    assert result.errors == ()


def test_cluster_image_store_a_refused_prune_is_an_error(tmp_path: Path) -> None:
    result = _handle(tmp_path, _Host(prune_code=1))
    assert any(e.startswith("cluster_images exit 1") for e in result.errors)


@pytest.mark.parametrize("value", [0, -1, True])
def test_cluster_image_store_size_that_is_no_size_is_refused(value: float) -> None:
    with pytest.raises(ValueError, match="cluster_image_store_max_gb"):
        ModelLabDiskHygieneDeployment("c.yaml", cluster_image_store_max_gb=value)
