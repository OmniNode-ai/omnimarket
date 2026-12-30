# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_serve_units restarts a running serve only while it holds no unit (OMN-28225 AC5)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

from tests.nodes.node_host_installer_serve_units.test_host_serve_units import (
    REFRESH_UNIT,
    SERVE_ENV,
    SERVE_UNIT,
    Host,
    _installed_and_running,
    _restarts,
)
from tests.nodes.node_host_installer_serve_units.test_host_serve_units_launchd import (
    MacHost,
)

PIDS = {SERVE_UNIT: "101", REFRESH_UNIT: "202"}


class PerUnitHost(Host):
    """Each unit has its own pid; ``busy`` names the units whose process has a child."""

    busy: tuple[str, ...] = ()
    pgrep_rc: int | None = None
    moved_time: int | None = None

    def run(
        self, argv: Sequence[str], cwd: Path | None = None, unset: Sequence[str] = ()
    ) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        if argv[:3] == ["systemctl", "--user", "show"] and "MainPID" in argv:
            self.commands.append(argv)
            return subprocess.CompletedProcess(argv, 0, f"{PIDS[argv[-1]]}\n", "")
        if argv[:1] == ["pgrep"]:
            self.commands.append(argv)
            if self.pgrep_rc is not None:
                return subprocess.CompletedProcess(argv, self.pgrep_rc, "", "failed")
            kids = "9\n" if argv[-1] in {PIDS[u] for u in self.busy} else ""
            return subprocess.CompletedProcess(argv, 0 if kids else 1, kids, "")
        if argv[:1] == ["git"] and "reflog" in argv and self.moved_time is not None:
            self.commands.append(argv)
            return subprocess.CompletedProcess(
                argv, 0, f"HEAD@{{{self.moved_time}}}\n", ""
            )
        return super().run(argv, cwd, unset)


def _running(tmp_path: Path) -> PerUnitHost:
    host = PerUnitHost(tmp_path)
    host.handler().handle(host.request(mode="install"))
    host.commands.clear()
    host.active = "active\n"
    return host


def _restarted(host: Host) -> list[str]:
    return [c[3] for c in _restarts(host)]


def test_a_busy_unit_is_not_restarted_after_an_idle_one_was(tmp_path: Path) -> None:
    host = _running(tmp_path)
    host.started, host.head_time = 1_000, 2_000
    host.busy = (REFRESH_UNIT,)
    result = host.handler().handle(host.request(mode="install"))
    assert result.status == "success", result.stderr
    assert _restarted(host) == [SERVE_UNIT]
    assert result.reason == "serve-restart-held"
    assert f"held: {REFRESH_UNIT}" in result.stdout


def test_a_busy_unit_with_changed_files_is_held_then_restarted_when_idle(
    tmp_path: Path,
) -> None:
    host = _installed_and_running(tmp_path)
    env = host.home / ".config/app" / SERVE_ENV
    env.write_text("OLD=1\n")
    host.children = 1
    held = host.handler().handle(host.request(mode="install"))
    assert SERVE_UNIT not in _restarted(host)
    assert held.reason == "serve-restart-held"
    assert env.read_text() == "OLD=1\n"

    host.commands.clear()
    host.children = 0
    applied = host.handler().handle(host.request(mode="install"))
    assert _restarted(host) == [SERVE_UNIT]
    assert applied.changed is True
    assert env.read_text() != "OLD=1\n"


def test_an_unreadable_child_listing_counts_as_busy(tmp_path: Path) -> None:
    host = _running(tmp_path)
    host.started, host.head_time, host.pgrep_rc = 1_000, 2_000, 127
    result = host.handler().handle(host.request(mode="install"))
    assert not _restarted(host)
    assert result.reason == "serve-restart-held"


def test_an_idle_serve_older_than_the_checkout_move_is_restarted(
    tmp_path: Path,
) -> None:
    """The commit is older than the process, but the checkout took it after the process started."""
    host = _running(tmp_path)
    host.started, host.head_time, host.moved_time = 2_000, 1_000, 3_000
    host.handler().handle(host.request(mode="install"))
    assert _restarted(host) == [SERVE_UNIT, REFRESH_UNIT]


def test_launchd_holds_a_changed_plist_while_a_unit_runs(tmp_path: Path) -> None:
    host = MacHost(tmp_path)
    host.handler().handle(host.plist_request(mode="install"))
    path = next((host.home / "Library/LaunchAgents").iterdir())
    path.write_bytes(b"stale")
    host.commands.clear()
    host.children = 1
    result = host.handler().handle(host.plist_request(mode="install"))
    assert not host.launchctl("bootout")
    assert not host.launchctl("bootstrap")
    assert result.reason == "serve-restart-held"
    assert path.read_bytes() == b"stale"
