# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the needrestart file that keeps a package upgrade from restarting the lab k3s agent.

The daily unattended upgrade replaced Kerberos libraries and needrestart then restarted every service that had the old
ones loaded, the k3s agent among them: the node read NotReady and its pods started again in the middle of a lab roll.
The contract declares one file under needrestart's ``conf.d`` whose one setting leaves that service alone. The handler
writes it, reads it back and leaves a matching file untouched. It never restarts a service, needrestart included (it
reads its configuration on each run), and a host without needrestart gets the file too, so a later install of the
package finds it.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from omnimarket.nodes.node_host_installer_needrestart_units.models.model_needrestart_units import (
    ModelNeedrestartUnitsRequest,
    ModelNeedrestartUnitsResult,
    ModelNeedrestartUnitsWiring,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


def installed_matches(target: Path, content: str, mode: int) -> bool:
    """Whether ``target`` holds exactly the declared bytes with the declared mode."""
    if not target.is_file():
        return False
    return (
        target.read_bytes() == content.encode("utf-8")
        and target.stat().st_mode & 0o777 == mode
    )


class HandlerNeedrestartUnits:
    """``handle(request) -> result``: install, inspect or remove one needrestart setting file."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelNeedrestartUnitsRequest
    ) -> ModelNeedrestartUnitsResult:
        try:
            return self._handle(request)
        except OSError as exc:
            return ModelNeedrestartUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="failure",
                exit_code=1,
                stderr=f"{exc}\n",
            )

    def _handle(
        self, request: ModelNeedrestartUnitsRequest
    ) -> ModelNeedrestartUnitsResult:
        wiring: ModelNeedrestartUnitsWiring = self._container.get_service(
            ModelNeedrestartUnitsWiring
        )
        unit = wiring.units[request.unit]
        declared, content = unit.path, unit.content
        mode = int(unit.mode, 8)
        target = wiring.root / declared.lstrip("/")

        def result(
            code: int = 0, stdout: str = "", stderr: str = "", changed: bool = False
        ) -> ModelNeedrestartUnitsResult:
            return ModelNeedrestartUnitsResult(
                unit=request.unit,
                mode=request.mode,
                status="failure" if code else "success",
                exit_code=code,
                stdout=stdout,
                stderr=stderr,
                changed=changed,
            )

        current = installed_matches(target, content, mode)
        if request.mode == "dry-run":
            verb = "unchanged" if current else "would write"
            return result(stdout=f"{verb} {declared}\n{content}")
        if request.mode == "status":
            state = "installed" if current else "NOT INSTALLED"
            return result(0 if current else 1, stdout=f"{state} {declared}\n")
        if request.mode == "uninstall":
            if not target.exists():
                return result(stdout=f"absent {declared}\n")
            done = wiring.runner([*wiring.sudo, "rm", "-f", str(target)])
            if done.returncode:
                return result(done.returncode, stderr=done.stderr)
            return result(stdout=f"removed {declared}\n", changed=True)

        if current:
            return result(stdout=f"unchanged {declared}\n")
        with tempfile.TemporaryDirectory(prefix="needrestart-units-") as scratch:
            staged = Path(scratch) / target.name
            staged.write_text(content, encoding="utf-8")
            done = wiring.runner(
                [
                    *wiring.sudo,
                    "install",
                    "-D",
                    "-m",
                    f"{mode:04o}",
                    str(staged),
                    str(target),
                ]
            )
        if done.returncode:
            return result(done.returncode, stderr=done.stderr)
        if not installed_matches(target, content, mode):
            return result(
                1,
                stderr=f"{declared} read back differs from the declared file\n",
                changed=target.exists(),
            )
        return result(stdout=f"installed {declared} and read it back\n", changed=True)
