# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The composition of the needrestart installer: reads the contract's declarations and binds them into a container."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_host_installer_needrestart_units.models.model_needrestart_units import (
    ModelNeedrestartUnit,
    ModelNeedrestartUnitsRequest,
    ModelNeedrestartUnitsWiring,
    Runner,
)
from omnimarket.nodes.node_host_installer_needrestart_units.node import (
    NodeHostInstallerNeedrestartUnits,
)


def load_declarations() -> dict[str, Any]:
    text = (
        resources.files("omnimarket.nodes.node_host_installer_needrestart_units")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text))


def command_runner(seconds: int) -> Runner:
    def run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                list(argv), capture_output=True, text=True, check=False, timeout=seconds
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return subprocess.CompletedProcess(list(argv), 127, "", str(exc))

    return run


def host_wiring(
    root: Path, sudo: tuple[str, ...] | None = None, runner: Runner | None = None
) -> ModelNeedrestartUnitsWiring:
    declared = load_declarations()
    if sudo is None:
        sudo = () if os.geteuid() == 0 else ("sudo", "-n")
    return ModelNeedrestartUnitsWiring(
        units={
            name: ModelNeedrestartUnit.model_validate(unit)
            for name, unit in declared["units"].items()
        },
        runner=runner or command_runner(int(declared["command_timeout_seconds"])),
        root=root,
        sudo=sudo,
    )


async def installer_container(
    wiring: ModelNeedrestartUnitsWiring,
) -> ModelONEXContainer:
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        ModelNeedrestartUnitsWiring, wiring
    )
    return container


def main() -> int:
    """Run the request read from standard input against this host."""
    request = ModelNeedrestartUnitsRequest.model_validate_json(sys.stdin.read())
    container = asyncio.run(installer_container(host_wiring(Path("/"))))
    node = NodeHostInstallerNeedrestartUnits(container)
    result = node.handle(request)
    sys.stdout.write(result.model_dump_json(indent=1) + "\n")
    sys.stderr.write(result.stderr)
    return result.exit_code
