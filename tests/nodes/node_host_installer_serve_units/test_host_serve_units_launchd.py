# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_serve_units on a launchd (macOS) host: the plist, the install and the restart of a serve behind its clone (OMN-19998)."""

from __future__ import annotations

import plistlib
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_host_installer_serve_units.models.model_serve_units import (
    ModelServeUnitsOverlay,
    ModelServeUnitsRequest,
)
from tests.nodes.node_host_installer_serve_units.test_host_serve_units import (
    REFRESH_UNIT,
    SERVE_ENV,
    SERVE_UNIT,
    Host,
    _overlay,
)

LABEL = "ai.omninode." + SERVE_UNIT.removesuffix(".service")
REFRESH_LABEL = "ai.omninode." + REFRESH_UNIT.removesuffix(".service")
NOW = 10_000
UID = 501
SERVE_PID = 777


class MacHost(Host):
    """A launchd host: ``launchctl print`` answers the serve's pid, ``ps`` how long it has run."""

    def __init__(self, tmp_path: Path, *, loaded: bool = True) -> None:
        super().__init__(tmp_path)
        self.loaded = loaded

    def run(
        self, argv: Sequence[str], cwd: Path | None = None, unset: Sequence[str] = ()
    ) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        if argv[:2] == ["launchctl", "bootout"]:
            self.commands.append(argv)
            self.loaded = False
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["launchctl", "bootstrap"]:
            self.commands.append(argv)
            self.loaded = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["launchctl", "print"]:
            self.commands.append(argv)
            if not self.loaded:
                return subprocess.CompletedProcess(argv, 113, "", "not found")
            return subprocess.CompletedProcess(
                argv, 0, f"state = running\n\tpid = {SERVE_PID}\n", ""
            )
        if argv[:1] == ["ps"]:
            self.commands.append(argv)
            return subprocess.CompletedProcess(argv, 0, f"{NOW - self.started}\n", "")
        if argv[:1] == ["systemctl"] or argv[:1] == ["loginctl"]:
            raise AssertionError(f"a launchd host ran {argv}")
        return super().run(argv, cwd, unset)

    def launchctl(self, verb: str) -> list[list[str]]:
        return [c for c in self.commands if c[:2] == ["launchctl", verb]]

    def wiring(self, **kw: object) -> dict[str, object]:
        return {
            **super().wiring(**kw),
            "uid": lambda: UID,
            "clock": lambda: NOW,
            "sleep": lambda _seconds: None,
        }

    def plist_request(self, **kw: Any) -> ModelServeUnitsRequest:
        return self.request(platform="launchd", **kw)


def test_launchd_dry_run_renders_the_clone_refresh_plist(tmp_path: Path) -> None:
    host = MacHost(tmp_path)
    result = host.handler().handle(host.plist_request())
    assert result.status == "success", result.stderr
    plist = plistlib.loads(result.environments[f"{REFRESH_LABEL}.plist"].encode())
    assert plist["Label"] == REFRESH_LABEL
    # A clean SIGTERM stop stays stopped; a crash restarts.
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    command = plist["ProgramArguments"][2]
    assert "handler_canonical_clone_refresh_serve serve" in command
    assert '--sync-command "$CLONE_REFRESH_SYNC_COMMAND"' in command
    env = plist["EnvironmentVariables"]
    assert env["CLONE_REFRESH_HOST_NAME"] == "pool-a"
    assert env["CLONE_REFRESH_BUS_LANE"] == "test-lane"
    # launchd passes values as written: the systemd environment-file quoting must not survive.
    assert env["CLONE_REFRESH_SYNC_COMMAND"].startswith("python3 ")
    assert env["CLONE_REFRESH_SYNC_COMMAND"].endswith("sync --repo {repo}")
    assert plist["StandardOutPath"].endswith("refresh-a/serve.log")


def test_launchd_dry_run_renders_one_plist_per_declared_unit(
    tmp_path: Path,
) -> None:
    host = MacHost(tmp_path)
    result = host.handler().handle(host.plist_request())
    assert result.status == "success", result.stderr
    assert set(result.environments) == {f"{LABEL}.plist", f"{REFRESH_LABEL}.plist"}
    plist = plistlib.loads(result.environments[f"{LABEL}.plist"].encode())
    assert plist["Label"] == LABEL
    assert plist["KeepAlive"] is True
    assert plist["ProgramArguments"][:2] == ["/bin/bash", "-c"]
    assert "omnimarket.lab_work.cli serve" in plist["ProgramArguments"][2]
    env = plist["EnvironmentVariables"]
    assert env["LAB_WORK_HOST_NAME"] == "pool-a"
    assert env["LAB_WORK_BUS_LANE"] == "test-lane"
    assert env["OMNIBASE_PATH"] == str(host.root)
    assert env["ONEX_SKILL_OVERLAY_ROOTS"].startswith(str(host.root))
    assert not host.launchctl("bootstrap")


def test_launchd_install_never_runs_a_systemd_command(tmp_path: Path) -> None:
    host = MacHost(tmp_path)
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.status == "success", result.stderr
    assert not [c for c in host.commands if c[0] in ("systemctl", "loginctl")]


def test_launchd_install_writes_the_plist_and_bootstraps_an_unloaded_serve(
    tmp_path: Path,
) -> None:
    host = MacHost(tmp_path, loaded=False)
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.status == "success", result.stderr
    assert result.changed is True
    path = host.home / "Library/LaunchAgents" / f"{LABEL}.plist"
    assert plistlib.loads(path.read_bytes())["Label"] == LABEL
    refresh = path.with_name(f"{REFRESH_LABEL}.plist")
    assert host.launchctl("bootstrap") == [
        ["launchctl", "bootstrap", f"gui/{UID}", str(path)],
        ["launchctl", "bootstrap", f"gui/{UID}", str(refresh)],
    ]


def test_launchd_install_of_an_unchanged_up_to_date_serve_changes_nothing(
    tmp_path: Path,
) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    host.commands.clear()
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.status == "success", result.stderr
    assert result.changed is False
    assert not host.launchctl("kickstart")
    assert not host.launchctl("bootstrap")


def test_launchd_install_restarts_a_serve_that_started_before_its_clone_head(
    tmp_path: Path,
) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    host.commands.clear()
    host.started, host.head_time = 1_000, 2_000
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert host.launchctl("kickstart") == [
        ["launchctl", "kickstart", "-k", f"gui/{UID}/{LABEL}"],
        ["launchctl", "kickstart", "-k", f"gui/{UID}/{REFRESH_LABEL}"],
    ]


def test_launchd_install_holds_the_restart_while_a_lab_work_unit_runs(
    tmp_path: Path,
) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    host.commands.clear()
    host.started, host.head_time, host.children = 1_000, 2_000, 1
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.status == "success", result.stderr
    assert result.reason == "serve-restart-held"
    assert not host.launchctl("kickstart")
    assert ["pgrep", "-P", str(SERVE_PID)] in host.commands


def test_launchd_install_of_a_changed_plist_restarts_the_serve(tmp_path: Path) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    path = host.home / "Library/LaunchAgents" / f"{LABEL}.plist"
    path.write_bytes(b"stale")
    host.commands.clear()
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.changed is True
    assert plistlib.loads(path.read_bytes())["Label"] == LABEL
    assert host.launchctl("bootout")
    assert host.launchctl("bootstrap")


class LingeringHost(MacHost):
    """``launchctl bootout`` returns before the label is gone: ``print`` still answers and ``bootstrap`` fails with 5."""

    def __init__(self, tmp_path: Path, *, lingers: int) -> None:
        super().__init__(tmp_path)
        self.lingers = lingers
        self.booted_out = False
        self.naps: list[float] = []

    def run(
        self, argv: Sequence[str], cwd: Path | None = None, unset: Sequence[str] = ()
    ) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        if argv[:2] == ["launchctl", "bootout"]:
            self.commands.append(argv)
            self.booted_out = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        if self.booted_out and argv[:2] == ["launchctl", "print"]:
            if self.lingers > 0:
                self.lingers -= 1
                return super().run(argv, cwd, unset)
            self.commands.append(argv)
            return subprocess.CompletedProcess(argv, 113, "", "not found")
        if self.booted_out and argv[:2] == ["launchctl", "bootstrap"]:
            self.commands.append(argv)
            if self.lingers > 0:
                return subprocess.CompletedProcess(
                    argv, 5, "", "Bootstrap failed: 5: Input/output error"
                )
            return subprocess.CompletedProcess(argv, 0, "", "")
        return super().run(argv, cwd, unset)

    def wiring(self, **kw: object) -> dict[str, object]:
        return {**super().wiring(**kw), "sleep": self.naps.append}


def test_launchd_install_of_a_changed_plist_waits_for_the_bootout_before_bootstrap(
    tmp_path: Path,
) -> None:
    host = LingeringHost(tmp_path, lingers=2)
    host.booted_out = False
    path = host.home / "Library/LaunchAgents" / f"{LABEL}.plist"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"stale")
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert host.naps
    assert host.launchctl("bootstrap")


def test_launchd_install_gives_up_when_the_label_never_unloads(tmp_path: Path) -> None:
    host = LingeringHost(tmp_path, lingers=10_000)
    path = host.home / "Library/LaunchAgents" / f"{LABEL}.plist"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"stale")
    result = host.handler().handle(host.plist_request(mode="install"))
    assert result.status == "failure"
    assert "still loaded" in result.stderr
    assert not host.launchctl("bootstrap")


def test_launchd_uninstall_boots_out_and_removes_the_plist(tmp_path: Path) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    host.commands.clear()
    result = host.handler().handle(host.plist_request(mode="uninstall"))
    assert result.status == "success", result.stderr
    assert not (host.home / "Library/LaunchAgents" / f"{LABEL}.plist").exists()
    assert not (host.home / "Library/LaunchAgents" / f"{REFRESH_LABEL}.plist").exists()
    assert host.launchctl("bootout") == [
        ["launchctl", "bootout", f"gui/{UID}/{LABEL}"],
        ["launchctl", "bootout", f"gui/{UID}/{REFRESH_LABEL}"],
    ]


def test_systemd_platform_still_refuses_a_local_host(tmp_path: Path) -> None:
    host = Host(tmp_path)
    result = host.handler(hosts=lambda: host.table(local=True)).handle(host.request())
    assert result.reason == "local-host"


def test_launchd_platform_accepts_the_local_launching_host(tmp_path: Path) -> None:
    host = MacHost(tmp_path)
    result = host.handler(hosts=lambda: host.table(local=True)).handle(
        host.plist_request()
    )
    assert result.status == "success", result.stderr


def test_serve_env_name_is_still_used_by_the_systemd_path(tmp_path: Path) -> None:
    host = Host(tmp_path)
    assert SERVE_ENV in host.handler().handle(host.request()).environments


def test_launchd_label_drops_the_onex_word_of_the_declared_unit_name(
    tmp_path: Path,
) -> None:
    """A macOS host runs its serve under a label without the word onex-; the declared unit name must take that label over."""
    host = MacHost(tmp_path)
    base = _overlay(host.roots).model_dump()
    base["serve"]["name"] = "onex-unit-a.service"
    base["clone_refresh"]["name"] = "onex-unit-b.service"
    declared = ModelServeUnitsOverlay.model_validate(base)
    result = host.handler(overlay=lambda: declared).handle(host.plist_request())
    assert set(result.environments) == {
        "ai.omninode.unit-a.plist",
        "ai.omninode.unit-b.plist",
    }
