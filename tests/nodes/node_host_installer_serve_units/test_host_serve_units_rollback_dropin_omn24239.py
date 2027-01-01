# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_serve_units retires a drop-in that takes a serve's code from a lane worktree (OMN-24239).

A rollback drop-in written by hand outlives the lane that wrote it: the installer rendered the unit and environment files
and never read ``<unit>.d``, so the serve stayed rooted in a lane worktree after every later install, and the host drift
check kept its ``unit-root`` item open.

Seam: the host drift check judges a unit's code roots from ``WorkingDirectory``, ``Environment=PYTHONPATH`` and the
``Exec*`` program and ``--repo-root``/``--project``/``--directory`` arguments, and calls a root a lane worktree when a
path segment is ``omni_worktrees``. ``CHECKER_ROOT_FORMS`` spells those forms here; the installer retires every one.

``unit: serve-drop-ins`` does only the retiring. Install refuses a work root volume above 85 percent used, which on such
a host left the drop-in in place although retiring it writes nothing to that volume.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.work_root_volume_bar import ModelVolumeReading
from tests.nodes.node_host_installer_serve_units.test_host_serve_units import (
    SERVE_UNIT,
    Host,
    _installed_and_running,
    _restarts,
)

LANE_SRC = "/srv/registry/omni_worktrees/OMN-1/omnimarket/src"
ROLLBACK = f"[Service]\nEnvironment=PYTHONPATH={LANE_SRC}\n"

CHECKER_ROOT_FORMS = {
    "pythonpath": ROLLBACK,
    "pythonpath-quoted-list": f'[Service]\nEnvironment="PYTHONPATH=/srv/a:{LANE_SRC}" X=1\n',
    "working-directory": "[Service]\nWorkingDirectory=-/srv/registry/omni_worktrees/OMN-1/omnimarket\n",
    "exec-program": "[Service]\nExecStart=\nExecStart=/srv/omni_worktrees/OMN-1/bin/serve --flag\n",
    "exec-repo-root": "[Service]\nExecStart=\nExecStart=/usr/bin/run --repo-root /srv/omni_worktrees/OMN-1/x\n",
    "exec-project-continued": "[Service]\nExecStart=\nExecStart=/usr/bin/uv run --project \\\n  /srv/omni_worktrees/OMN-1/x\n",
    "exec-directory": "[Service]\nExecStartPre=-/usr/bin/uv --directory /srv/omni_worktrees/OMN-1/x sync\n",
    "serve-root": "[Service]\nEnvironment=OMNIBASE_PATH=/srv/registry/omni_worktrees/OMN-1\n",
}


def _drop_in(
    host: Host, text: str, unit: str = SERVE_UNIT, name: str = "rollback.conf"
) -> Path:
    path = host.home / ".config/systemd/user" / f"{unit}.d" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _retired(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.name}.retired-*"))


def _restarted(host: Host) -> list[str]:
    return [c[3] for c in _restarts(host)]


@pytest.mark.parametrize("text", CHECKER_ROOT_FORMS.values(), ids=CHECKER_ROOT_FORMS)
def test_install_retires_every_root_form_the_drift_check_flags(
    tmp_path: Path, text: str
) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, text)
    result = host.handler().handle(host.request(mode="install"))
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert not path.exists()
    assert [p.read_text() for p in _retired(path)] == [text]
    assert f"retired drop-in: {path}" in result.stdout
    assert _restarted(host) == [SERVE_UNIT]
    systemctl = [c[2:] for c in host.commands if c[:2] == ["systemctl", "--user"]]
    assert systemctl.index(["daemon-reload"]) < systemctl.index(["restart", SERVE_UNIT])


@pytest.mark.parametrize(
    "text",
    [
        "[Service]\nEnvironment=PYTHONPATH=/srv/registry/omnimarket/src\n",
        "[Service]\nEnvironment=PRUNE_ROOT=/srv/registry/omni_worktrees\n",
        "[Service]\n# Environment=PYTHONPATH=/srv/omni_worktrees/OMN-1/src\nNice=5\n",
        "[Service]\nExecStartPost=/usr/bin/prune --root /srv/omni_worktrees\n",
        "[Service]\nEnvironment=PYTHONPATH=/srv/not_omni_worktrees/src\n",
    ],
)
def test_a_drop_in_that_takes_no_code_from_a_worktree_stays(
    tmp_path: Path, text: str
) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, text)
    result = host.handler().handle(host.request(mode="install"))
    assert result.status == "success", result.stderr
    assert result.changed is False
    assert path.read_text() == text
    assert not _retired(path)
    assert not _restarted(host)


def test_a_busy_unit_keeps_its_drop_in_until_it_is_idle(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, ROLLBACK)
    host.children = 1
    held = host.handler().handle(host.request(mode="install"))
    assert held.status == "success", held.stderr
    assert held.reason == "serve-restart-held"
    assert f"held: {SERVE_UNIT}" in held.stdout
    assert path.read_text() == ROLLBACK
    assert SERVE_UNIT not in _restarted(host)

    host.children = 0
    host.commands.clear()
    done = host.handler().handle(host.request(mode="install"))
    assert done.reason == ""
    assert not path.exists()
    assert _restarted(host) == [SERVE_UNIT]


def test_dry_run_names_the_drop_in_and_writes_nothing(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, ROLLBACK)
    result = host.handler().handle(host.request(mode="dry-run"))
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert f"would retire drop-in: {path}" in result.stdout
    assert LANE_SRC in result.stdout
    assert path.read_text() == ROLLBACK
    assert not _retired(path)
    assert not [c for c in host.commands if "restart" in c or "daemon-reload" in c]


def test_status_names_the_drop_in(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, ROLLBACK)
    result = host.handler().handle(host.request(mode="status"))
    assert f"lane-worktree drop-in: {path}" in result.stdout
    assert path.read_text() == ROLLBACK


def test_uninstalled_host_dry_run_is_unchanged_without_a_drop_in(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    result = host.handler().handle(host.request(mode="dry-run"))
    assert result.changed is False
    assert result.stdout == "".join(result.environments.values())


def _full_volume(path: Path) -> ModelVolumeReading:
    """A volume above the installer's 85 percent work root bar."""
    return ModelVolumeReading(path=str(path), used_bytes=88, available_bytes=12)


def test_full_volume_refuses_install_but_serve_drop_ins_retires(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, ROLLBACK)
    refused = host.handler(volume=_full_volume).handle(host.request(mode="install"))
    assert refused.status == "refused"
    assert refused.reason == "work-root-volume-over-bar"
    assert path.read_text() == ROLLBACK
    unit_file = host.home / ".config/systemd/user" / SERVE_UNIT
    env_files = sorted((host.home / ".config/app").iterdir())
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in [unit_file, *env_files]]
    host.commands.clear()
    result = host.handler(volume=_full_volume).handle(
        host.request(unit="serve-drop-ins", mode="install")
    )
    assert result.status == "success", result.stderr
    assert result.changed is True
    assert not path.exists()
    assert [p.read_text() for p in _retired(path)] == [ROLLBACK]
    assert _restarted(host) == [SERVE_UNIT]
    systemctl = [c[2:] for c in host.commands if c[:2] == ["systemctl", "--user"]]
    assert systemctl.index(["daemon-reload"]) < systemctl.index(["restart", SERVE_UNIT])
    assert [
        (p.read_bytes(), p.stat().st_mtime_ns) for p in [unit_file, *env_files]
    ] == before


def test_serve_drop_ins_holds_busy_unit_then_retires_when_idle(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, ROLLBACK)
    host.children = 1
    held = host.handler().handle(host.request(unit="serve-drop-ins", mode="install"))
    assert held.status == "success", held.stderr
    assert held.reason == "serve-restart-held"
    assert f"held: {SERVE_UNIT}" in held.stdout
    assert path.read_text() == ROLLBACK
    assert SERVE_UNIT not in _restarted(host)
    host.children = 0
    host.commands.clear()
    done = host.handler().handle(host.request(unit="serve-drop-ins", mode="install"))
    assert done.reason == ""
    assert not path.exists()
    assert _restarted(host) == [SERVE_UNIT]


def test_serve_drop_ins_dry_run_and_status_write_nothing(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    path = _drop_in(host, ROLLBACK)
    host.commands.clear()
    dry = host.handler().handle(host.request(unit="serve-drop-ins", mode="dry-run"))
    assert dry.changed is True
    assert f"would retire drop-in: {path}" in dry.stdout
    assert LANE_SRC in dry.stdout
    status = host.handler().handle(host.request(unit="serve-drop-ins", mode="status"))
    assert status.changed is False
    assert (
        f"lane-worktree drop-in: {path} (takes code from {LANE_SRC})" in status.stdout
    )
    assert path.read_text() == ROLLBACK
    assert not _retired(path)
    assert not [c for c in host.commands if "restart" in c or "daemon-reload" in c]


def test_serve_drop_ins_retires_for_inactive_unit_without_restart(
    tmp_path: Path,
) -> None:
    host = _installed_and_running(tmp_path)
    host.active = "inactive\n"
    path = _drop_in(host, ROLLBACK)
    host.commands.clear()
    result = host.handler().handle(host.request(unit="serve-drop-ins", mode="install"))
    assert result.status == "success", result.stderr
    assert not path.exists()
    assert _retired(path)
    assert not _restarted(host)


def test_serve_drop_ins_refuses_launchd_and_uninstall(tmp_path: Path) -> None:
    host = _installed_and_running(tmp_path)
    _drop_in(host, ROLLBACK)
    launchd = host.handler().handle(
        host.request(unit="serve-drop-ins", mode="install", platform="launchd")
    )
    assert launchd.status == "refused"
    assert launchd.reason == "serve-drop-ins-systemd-only"
    uninstall = host.handler().handle(
        host.request(unit="serve-drop-ins", mode="uninstall")
    )
    assert uninstall.status == "refused"
    assert uninstall.reason == "serve-drop-ins-never-restores"
