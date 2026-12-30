# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_net_units: a running service is moved into the slice its declaration names (OMN-28167).

The fake host answers as systemd 255 was measured to on scratch units: with ``KillMode=process`` the children of a
stopped service stay in its cgroup, systemd then keeps that cgroup, and a restart starts the service there again
whatever ``Slice=`` now says. Only an emptied cgroup is released, and the next start uses the declared slice. Every
payload, host name and number below is fixture input; the node holds none.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
    HandlerNetUnits,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelNetUnitsRequest,
)

SERVICE = "control.service"
OLD = f"/system.slice/{SERVICE}"
NEW = f"/control.slice/{SERVICE}"
DROPIN = "[Service]\nSlice=control.slice\n"
DROPIN_PATH = f"/etc/systemd/system/{SERVICE}.d/10-slice.conf"
CHILDREN = [4101, 4102, 4103]


def make_overlay(path: Path) -> Path:
    path.mkdir(parents=True)
    document: dict[str, Any] = {
        "schema": "host_net_units.v1",
        "units": {
            "control": {
                "kind": "systemd-system-service",
                "platform": "linux",
                "hosts": ["pool-a"],
                "service": SERVICE,
                "files": [
                    {
                        "content": DROPIN,
                        "destination": DROPIN_PATH,
                        "mode": "0644",
                        "sha256": hashlib.sha256(DROPIN.encode()).hexdigest(),
                    }
                ],
            }
        },
    }
    (path / "units.yaml").write_text(yaml.safe_dump(document))
    return path


class FakeSystemd:
    """One running service whose main process leaves children behind, as a ``KillMode=process`` unit does."""

    def __init__(self, fs: Path, *, cgroup: str = OLD, movable: bool = True) -> None:
        self.fs = fs
        self.calls: list[list[str]] = []
        self.movable = movable
        self.active = True
        self.slice = cgroup.split("/")[1]
        self.cgroup = cgroup
        self.moved: list[int] = []
        self._write(cgroup, [100, *CHILDREN])

    def _procs(self, cgroup: str) -> Path:
        return self.fs / "sys/fs/cgroup" / cgroup.lstrip("/") / "cgroup.procs"

    def _write(self, cgroup: str, pids: list[int]) -> None:
        path = self._procs(cgroup)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f"{pid}\n" for pid in pids))

    def _pids(self, cgroup: str) -> list[int]:
        path = self._procs(cgroup)
        return [int(p) for p in path.read_text().split()] if path.exists() else []

    def _stop(self) -> None:
        self.active = False
        self._write(self.cgroup, [p for p in self._pids(self.cgroup) if p in CHILDREN])

    def _start(self) -> None:
        # A cgroup that still holds processes is kept: the unit starts in it again.
        if not self._pids(self.cgroup):
            self.cgroup = f"/{self.slice}/{SERVICE}"
        self._write(self.cgroup, [200, *self._pids(self.cgroup)])
        self.active = True

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        out, code = "", 0
        if argv[0] == "busctl":
            code = 0 if self.movable else 1
            if self.movable:
                count = int(argv[argv.index("PIDs") + 2])
                start = argv.index("PIDs") + 3
                pids = [int(p) for p in argv[start : start + count]]
                self.moved += pids
                self._write(
                    self.cgroup,
                    [p for p in self._pids(self.cgroup) if p not in pids],
                )
        elif argv[0] == "systemctl":
            verb = argv[1]
            if verb == "daemon-reload":
                dropin = self.fs / DROPIN_PATH.lstrip("/")
                if dropin.exists():
                    self.slice = "control.slice"
            elif verb == "is-active":
                out, code = ("active\n", 0) if self.active else ("inactive\n", 3)
            elif verb == "show":
                held = self.cgroup if self.active or self._pids(self.cgroup) else ""
                out = f"Slice={self.slice}\nControlGroup={held}\n"
            elif verb == "stop":
                self._stop()
            elif verb == "start":
                if not self.active:
                    self._start()
            elif verb == "restart":
                self._stop()
                self._start()
        return subprocess.CompletedProcess(argv, code, out, "")

    def verbs(self) -> list[str]:
        return [c[1] if c[0] == "systemctl" else c[0] for c in self.calls]


def handler(host: FakeSystemd, fs: Path) -> HandlerNetUnits:
    return HandlerNetUnits(
        run=host,
        system=lambda: "Linux",
        sudo=[],
        fs_root=fs,
        sleep=lambda _seconds: None,
    )


def request(overlay: Path, mode: str = "install") -> ModelNetUnitsRequest:
    return ModelNetUnitsRequest(
        unit="control", mode=mode, host_name="pool-a", overlay_root=str(overlay)
    )


def changes(host: FakeSystemd) -> list[str]:
    return [v for v in host.verbs() if v not in ("show", "is-active")]


def test_service_slice_install_stops_moves_the_children_and_starts(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay")
    fs = tmp_path / "fs"
    host = FakeSystemd(fs)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert changes(host) == ["daemon-reload", "enable", "stop", "busctl", "start"]
    assert host.cgroup == NEW
    assert host.moved == CHILDREN
    move = next(c for c in host.calls if c[0] == "busctl")
    # the scope goes in the slice the processes are in: the new one is held while the service's jobs run
    assert move[move.index("Slice") + 2] == "system.slice"
    assert move[move.index("DefaultDependencies") + 2] == "false"
    assert "moved 3 processes" in result.stdout


def test_service_slice_that_already_runs_in_its_slice_is_restarted(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay")
    fs = tmp_path / "fs"
    host = FakeSystemd(fs, cgroup=NEW)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert changes(host) == ["daemon-reload", "enable", "restart"]
    again = handler(host, fs).handle(request(overlay))
    assert again.changed is False
    assert again.stdout.startswith("no change:")


def test_service_slice_move_that_fails_starts_the_service_and_fails(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay")
    fs = tmp_path / "fs"
    host = FakeSystemd(fs, movable=False)
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "failure"
    assert result.exit_code == 1
    assert result.reason == "slice-not-applied"
    assert changes(host)[-1] == "start"
    assert host.active, "the service is never left stopped"
    assert "control.slice" in result.stderr


def test_service_slice_status_and_reinstall_catch_a_service_left_outside(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay")
    fs = tmp_path / "fs"
    host = FakeSystemd(fs, movable=False)
    h = handler(host, fs)
    h.handle(request(overlay))
    read = h.handle(request(overlay, "status"))
    assert read.status == "failure"
    assert f"{SERVICE} runs in {OLD}, outside its slice control.slice" in read.stdout
    dry = h.handle(request(overlay, "dry-run"))
    assert dry.changed is True
    assert "would stop" in dry.stdout
    # nothing left to write, and the next install still moves it
    host.movable = True
    again = h.handle(request(overlay))
    assert again.status == "success", again.stderr
    assert again.changed is True
    assert host.cgroup == NEW
    assert h.handle(request(overlay, "status")).status == "success"


def test_service_slice_dropin_directory_is_created_by_the_privileged_write(
    tmp_path: Path,
) -> None:
    """A unit no package gave a ``.d`` directory: ``install`` without ``-D`` refused the drop-in on a lab host."""
    calls: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    HandlerNetUnits(run=run, sudo=["sudo", "-n"]).write(
        tmp_path / "control.service.d" / "10-slice.conf", b"[Service]\n", 0o644
    )
    assert calls[0][:4] == ["sudo", "-n", "install", "-D"]


class SlowStart(FakeSystemd):
    """A start or restart that outlives the installer's wait for one command; ``states`` are the readings after."""

    def __init__(self, fs: Path, states: list[tuple[str, str]]) -> None:
        super().__init__(fs, cgroup=NEW)
        self.states = states

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[:1] == ["systemctl"] and argv[1] in ("start", "restart"):
            super().__call__(argv)
            self.active = False
            return subprocess.CompletedProcess(argv, 127, "", "timed out")
        if argv[:2] == ["systemctl", "show"] and "ActiveState" in argv:
            self.calls.append(argv)
            state, sub = self.states.pop(0)
            self.active = state == "active"
            return subprocess.CompletedProcess(
                argv, 0, f"ActiveState={state}\nSubState={sub}\n", ""
            )
        return super().__call__(argv)


def test_start_wait_a_start_longer_than_one_command_is_followed_to_its_end(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay")
    fs = tmp_path / "fs"
    host = SlowStart(
        fs,
        [
            ("deactivating", "stop-sigterm"),
            ("activating", "start-post"),
            ("active", "running"),
        ],
    )
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert host.states == [], "the state was read until the start ended"
    assert f"{SERVICE} active" in result.stdout


def test_start_wait_a_long_start_of_a_down_service_is_followed_to_its_end(
    tmp_path: Path,
) -> None:
    overlay = make_overlay(tmp_path / "overlay")
    fs = tmp_path / "fs"
    handler(FakeSystemd(fs, cgroup=NEW), fs).handle(request(overlay))
    # the files are already as declared and the service is down, so the installer issues start, not restart
    host = SlowStart(fs, [("activating", "start-post"), ("active", "running")])
    host.active = False
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "success", result.stderr
    assert changes(host) == ["enable", "start"]
    assert host.states == [], "the state was read until the start ended"


@pytest.mark.parametrize(
    "end", [("failed", "failed"), ("activating", "auto-restart"), ("inactive", "dead")]
)
def test_start_wait_a_long_start_that_fails_is_a_failure(
    tmp_path: Path, end: tuple[str, str]
) -> None:
    overlay = make_overlay(tmp_path / "overlay")
    fs = tmp_path / "fs"
    host = SlowStart(fs, [("activating", "start-post"), end])
    result = handler(host, fs).handle(request(overlay))
    assert result.status == "failure"
    assert "restart" in result.stderr
