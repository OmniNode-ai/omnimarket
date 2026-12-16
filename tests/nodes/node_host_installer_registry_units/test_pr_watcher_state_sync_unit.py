# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pr-watcher-state-sync registry unit renders an rsync from the named serve host, and refuses without one."""

import subprocess
from pathlib import Path

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.watcher_state_sync_unit import (
    render_state_sync,
    run_state_sync,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)


def request(tmp_path: Path, host: str = "serve-host", mode: str = "dry-run"):
    return ModelRegistryUnitsRequest(
        unit="pr-watcher-state-sync",
        mode=mode,
        home=str(tmp_path / "home"),
        registry_root=str(tmp_path / "reg"),
        watcher_serve_host=host,
    )


def noop(argv) -> "subprocess.CompletedProcess[str]":
    return subprocess.CompletedProcess(list(argv), 0, "", "")


def test_service_rsyncs_from_the_serve_host_to_the_first_path(tmp_path: Path) -> None:
    unit = load_units()["pr-watcher-state-sync"]
    service, timer = render_state_sync(request(tmp_path), unit)
    target = tmp_path / "reg" / ".claude_scratch/pr-watcher/state.json"
    assert (
        f"ExecStart=/usr/bin/rsync -a --update -e 'ssh -o BatchMode=yes -o ConnectTimeout=10' serve-host:{target} {target}"
        in service
    )
    assert "OnUnitActiveSec=60" in timer
    assert "ExecCondition" not in service


def test_install_without_a_serve_host_is_refused(tmp_path: Path) -> None:
    unit = load_units()["pr-watcher-state-sync"]
    done = run_state_sync(request(tmp_path, host=""), unit, run=noop)
    assert done.exit_code == 1
    assert "watcher_serve_host" in done.stderr


def test_install_writes_both_files_and_enables_the_timer(tmp_path: Path) -> None:
    unit = load_units()["pr-watcher-state-sync"]
    seen: list[list[str]] = []

    def run(argv):
        seen.append(list(argv))
        return noop(argv)

    done = run_state_sync(request(tmp_path, mode="install"), unit, run=run)
    assert done.exit_code == 0
    unit_dir = tmp_path / "home/.config/systemd/user"
    assert (unit_dir / "onex-pr-watcher-state-sync.service").is_file()
    assert (unit_dir / "onex-pr-watcher-state-sync.timer").is_file()
    assert ["systemctl", "--user", "enable", "onex-pr-watcher-state-sync.timer"] in seen
