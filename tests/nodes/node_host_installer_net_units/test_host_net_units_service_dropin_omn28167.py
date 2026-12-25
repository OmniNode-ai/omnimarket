# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_net_units: drop-ins of a packaged service, which is never enabled, restarted or stopped (OMN-28167).

A network client that exits cleanly stays down under `Restart=on-failure`. Its package owns the unit file, so the
host declares a drop-in only, and the node must not cut a running client to install it. Every host name and payload
below is fixture input.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
)

SERVICE = "netclient.service"
DESTINATION = f"/etc/systemd/system/{SERVICE}.d/onex-restart.conf"
CONTENT = "[Unit]\nStartLimitIntervalSec=0\n[Service]\nRestart=always\nRestartSec=5\n"


class ServiceHost:
    """systemctl for one packaged service whose three states the test sets."""

    def __init__(
        self, *, active: str = "active", enabled: str = "enabled", load: str = "loaded"
    ) -> None:
        self.active = active
        self.enabled = enabled
        self.load = load
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        verb = argv[1]
        out = ""
        code = 0
        if verb == "is-active":
            out, code = f"{self.active}\n", 0 if self.active == "active" else 3
        elif verb == "show":
            out = (
                f"LoadState={self.load}\nUnitFileState={self.enabled}\n"
                f"ActiveState={self.active}\n"
            )
        elif verb == "start":
            self.active = "active"
        return subprocess.CompletedProcess(argv, code, out, "")

    def changes(self) -> list[list[str]]:
        return [c[1:] for c in self.calls if c[1] not in ("is-active", "show")]


def overlay(tmp_path: Path, destination: str = DESTINATION) -> Path:
    root = tmp_path / "overlay"
    root.mkdir(exist_ok=True)
    document = {
        "schema": "host_net_units.v1",
        "units": {
            "netclient-restart": {
                "kind": "service-dropin",
                "platform": "linux",
                "hosts": ["pool-a"],
                "service": SERVICE,
                "files": [
                    {
                        "content": CONTENT,
                        "destination": destination,
                        "mode": "0644",
                        "sha256": hashlib.sha256(CONTENT.encode()).hexdigest(),
                    }
                ],
            }
        },
    }
    (root / "units.yaml").write_text(yaml.safe_dump(document))
    return root


def act(host: ServiceHost, tmp_path: Path, mode: str, destination: str = DESTINATION):
    node = HandlerNetUnits(
        run=host, system=lambda: "Linux", sudo=[], fs_root=tmp_path / "fs"
    )
    return node.handle(
        ModelNetUnitsRequest(
            unit="netclient-restart",
            mode=mode,
            host_name="pool-a",
            overlay_root=str(overlay(tmp_path, destination)),
        )
    )


def installed(tmp_path: Path) -> Path:
    return tmp_path / "fs" / DESTINATION.lstrip("/")


def test_install_beside_a_running_client_only_writes_and_reloads(
    tmp_path: Path,
) -> None:
    host = ServiceHost()
    result = act(host, tmp_path, "install")
    assert result.status == "success", result.stderr
    assert installed(tmp_path).read_text() == CONTENT
    assert host.changes() == [["daemon-reload"]]


def test_install_starts_an_enabled_client_that_is_down(tmp_path: Path) -> None:
    host = ServiceHost(active="inactive")
    result = act(host, tmp_path, "install")
    assert result.status == "success", result.stderr
    assert host.changes() == [["daemon-reload"], ["start", SERVICE]]


@pytest.mark.parametrize(
    ("enabled", "load"), [("disabled", "loaded"), ("", "not-found")]
)
def test_install_leaves_a_disabled_or_absent_client_alone(
    tmp_path: Path, enabled: str, load: str
) -> None:
    host = ServiceHost(active="inactive", enabled=enabled, load=load)
    result = act(host, tmp_path, "install")
    assert result.status == "success", result.stderr
    assert host.changes() == [["daemon-reload"]]


def test_a_rerun_changes_nothing_and_a_rerun_on_a_down_client_starts_it(
    tmp_path: Path,
) -> None:
    assert act(ServiceHost(), tmp_path, "install").status == "success"
    again = ServiceHost()
    result = act(again, tmp_path, "install")
    assert result.changed is False, result.stdout
    assert again.changes() == []
    down = ServiceHost(active="failed")
    result = act(down, tmp_path, "install")
    assert result.changed is True, result.stdout
    assert down.changes() == [["start", SERVICE]]


def test_status_reads_a_down_client_and_uninstall_never_stops_it(
    tmp_path: Path,
) -> None:
    assert act(ServiceHost(), tmp_path, "install").status == "success"
    status = act(ServiceHost(active="inactive"), tmp_path, "status")
    assert status.exit_code == 1
    assert f"{SERVICE} NOT RUNNING" in status.stdout
    host = ServiceHost()
    result = act(host, tmp_path, "uninstall")
    assert result.status == "success", result.stderr
    assert not installed(tmp_path).exists()
    assert host.changes() == [["daemon-reload"]]


@pytest.mark.parametrize(
    "destination",
    [
        f"/etc/systemd/system/{SERVICE}",
        "/etc/systemd/system/sshd.service.d/onex-restart.conf",
    ],
)
def test_a_destination_outside_the_services_dropin_directory_is_refused(
    tmp_path: Path, destination: str
) -> None:
    host = ServiceHost()
    result = act(host, tmp_path, "install", destination)
    assert result.status == "refused"
    assert result.reason == "destination-not-allowed"
    assert host.changes() == []
