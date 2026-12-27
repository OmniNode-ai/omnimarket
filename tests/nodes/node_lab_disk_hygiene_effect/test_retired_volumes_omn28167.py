# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A volume the settings declare retired is removed only while no container names it (OMN-28167)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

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


class _Host:
    """Volumes by name, each with the containers (running or stopped) that name it."""

    def __init__(self, volumes: dict[str, list[str]], broken: str = "") -> None:
        self.volumes, self.broken = volumes, broken
        self.calls: list[list[str]] = []

    def run(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        out, code = "", 0
        if argv[1] == "version":
            out = "29.8.1\n"
        elif argv[1:3] == ["volume", "ls"]:
            code, out = (
                int(self.broken == "ls"),
                "".join(f"{v}\n" for v in self.volumes),
            )
        elif argv[1:3] == ["ps", "-a"] and argv[3] == "--filter":
            name = argv[4].removeprefix("volume=")
            code = int(self.broken == "ps")
            out = "".join(f"{c}\n" for c in self.volumes[name])
        return subprocess.CompletedProcess(argv, code, out, "refused" if code else "")

    @property
    def removals(self) -> list[list[str]]:
        return [c for c in self.calls if c[1:3] == ["volume", "rm"]]


def _handle(tmp: Path, host: _Host, retired: tuple[str, ...], **request: Any) -> Any:
    (tmp / "census.yaml").write_text("lanes: {}\n")
    return HandlerLabDiskHygiene(
        overlay=ModelLabDiskHygieneDeployment("census.yaml", retired_volumes=retired),
        run=host.run,
        disk_free=lambda _: 1,
        which=lambda name: name,
    ).handle(ModelLabDiskHygieneRequest(tmp, **request))


def test_a_declared_volume_no_container_names_is_removed_without_force(
    tmp_path: Path,
) -> None:
    host = _Host({"old-toolcache": [], "other": []})
    result = _handle(tmp_path, host, ("old-toolcache", "gone-already"))
    assert host.removals == [["docker", "volume", "rm", "old-toolcache"]]
    assert result.removed_volumes == ("old-toolcache",)
    assert result.errors == ()


def test_a_declared_volume_a_stopped_container_names_is_kept(tmp_path: Path) -> None:
    host = _Host({"old-toolcache": ["c1"]})
    result = _handle(tmp_path, host, ("old-toolcache",))
    assert host.removals == []
    assert result.kept_volumes == ("old-toolcache",)


@pytest.mark.parametrize("broken", ["ls", "ps"])
def test_an_unreadable_engine_removes_no_volume(tmp_path: Path, broken: str) -> None:
    host = _Host({"old-toolcache": []}, broken=broken)
    result = _handle(tmp_path, host, ("old-toolcache",))
    assert host.removals == []
    assert result.errors


def test_a_dry_run_lists_the_volume_and_removes_nothing(tmp_path: Path) -> None:
    host = _Host({"old-toolcache": []})
    result = _handle(tmp_path, host, ("old-toolcache",), dry_run=True)
    assert host.removals == []
    assert result.removed_volumes == ("old-toolcache",)


def test_no_declaration_reads_no_volume(tmp_path: Path) -> None:
    host = _Host({"old-toolcache": []})
    _handle(tmp_path, host, ())
    assert [c for c in host.calls if c[1:3] == ["volume", "ls"]] == []
    assert host.removals == []


@pytest.mark.parametrize("name", ["", "-f", "a b", "../x"])
def test_a_name_that_is_not_a_volume_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="retired_volumes"):
        ModelLabDiskHygieneDeployment("census.yaml", retired_volumes=(name,))
