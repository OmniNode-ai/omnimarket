# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of the needrestart unit installer: request, node, host file, result (OMN-27589)."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_host_installer_needrestart_units.models.model_needrestart_units import (
    ModelNeedrestartUnitsRequest,
    ModelNeedrestartUnitsResult,
    Runner,
)
from omnimarket.nodes.node_host_installer_needrestart_units.node import (
    NodeHostInstallerNeedrestartUnits,
)
from omnimarket.nodes.node_host_installer_needrestart_units.runtime_needrestart_units import (
    command_runner,
    host_wiring,
    installer_container,
)

TARGET = "etc/needrestart/conf.d/onex-k3s-agent.conf"


def _run(
    root: Path, mode: str, runner: Runner | None = None
) -> ModelNeedrestartUnitsResult:
    wiring = host_wiring(root, sudo=(), runner=runner or command_runner(60))
    node = NodeHostInstallerNeedrestartUnits(asyncio.run(installer_container(wiring)))
    request = ModelNeedrestartUnitsRequest.model_validate(
        {"unit": "k3s-agent-needrestart", "mode": mode}
    )
    return node.handle(request)


def test_golden_chain_install_status_rerun_uninstall(tmp_path: Path) -> None:
    steps = [
        _run(tmp_path, mode)
        for mode in ("install", "status", "install", "uninstall", "status")
    ]
    assert [(step.exit_code, step.changed) for step in steps] == [
        (0, True),
        (0, False),
        (0, False),
        (0, True),
        (1, False),
    ]
    assert not (tmp_path / TARGET).exists()


def test_golden_chain_a_refused_write_is_a_failure(tmp_path: Path) -> None:
    def refused(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 1, "", "sudo: refused\n")

    result = _run(tmp_path, "install", refused)

    assert (result.status, result.exit_code, result.changed) == ("failure", 1, False)
    assert "refused" in result.stderr
    assert not (tmp_path / TARGET).exists()
