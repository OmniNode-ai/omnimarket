# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stopped container with restart always or unless-stopped is never removed, however old (OMN-28934)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.nodes.node_lab_disk_hygiene_effect.test_lab_disk_hygiene_effect import (
    OLD,
    FakeDocker,
    _handle,
)

pytestmark = pytest.mark.unit


class PolicyDocker(FakeDocker):
    """``docker inspect`` answers the restart policy in a third column, as the format asks for it."""

    def __init__(self, policies: dict[str, str]) -> None:
        super().__init__(
            [(cid, f"old-{cid}", "exited", "", OLD) for cid in policies],
        )
        self.policies = policies

    def run(self, argv: Sequence[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        done = super().run(argv, **kw)
        if list(argv)[1:2] != ["inspect"]:
            return done
        with_policy = "RestartPolicy" in list(argv)[3]
        lines = [
            f"{line}\t{self.policies[line.split(chr(9))[0]]}" if with_policy else line
            for line in done.stdout.splitlines()
        ]
        return subprocess.CompletedProcess(done.args, 0, "\n".join(lines) + "\n", "")


@pytest.mark.parametrize("policy", ["always", "unless-stopped"])
def test_a_stopped_container_set_to_restart_is_kept(
    tmp_path: Path, policy: str
) -> None:
    docker = PolicyDocker({"b1": policy, "b2": "no"})

    result = _handle(tmp_path, docker)

    assert list(result.removed_containers) == ["old-b2"]
    assert "old-b1" in result.kept_containers
    assert ["docker", "rm", "b2"] in docker.calls
