# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``schedule <action> --dry-run`` acts on nothing and names what the live run would do (OMN-28590).

The commands run through a recording runner and every file lives under a scratch home, so no real unit is touched.
The live runs are the control: they show the recorder sees each command, so an empty record means something.
"""

from __future__ import annotations

import os
import stat
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm
from omnimarket.nodes.node_lab_alarm.handlers.schedule import LabAlarmScheduler
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay

_NODE = Path(runtime_lab_alarm.__file__).parent
_MAC = "example-mac"
_LINUX = "example-linux"
_HOSTS = (_MAC, _LINUX)
_CONDITIONS = (None, "dev-tag-heartbeat")


def _raw() -> dict[str, Any]:
    loaded = yaml.safe_load(
        (_NODE / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    assert isinstance(loaded, dict)
    return loaded


def _overlay() -> ModelLabAlarmOverlay:
    return ModelLabAlarmOverlay.model_validate(_raw())


class _Runner:
    """Records each command; every command succeeds."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(command))
        return subprocess.CompletedProcess(list(command), 0, "", "")


#: The year 2000: far enough back that any write moves a modification time off it.
_OLD_NS = 946_684_800 * 1_000_000_000


def _tree(root: Path) -> list[Path]:
    return [root, *sorted(root.rglob("*"))]


def _age(root: Path) -> None:
    """Give the root and every path under it an old modification time, so a same-bytes write shows."""
    for path in _tree(root):
        os.utime(path, ns=(_OLD_NS, _OLD_NS), follow_symlinks=False)


def _snapshot(root: Path) -> dict[str, tuple[int, int, str | None, bytes | None]]:
    """The root and every path under it: mode, modification time, link target and a file's bytes.

    A directory's time moves when an entry is made or removed in it, even one that is gone again.
    """
    state: dict[str, tuple[int, int, str | None, bytes | None]] = {}
    for path in _tree(root):
        info = path.lstat()
        state[str(path)] = (
            info.st_mode,
            info.st_mtime_ns,
            os.readlink(path) if path.is_symlink() else None,
            path.read_bytes() if stat.S_ISREG(info.st_mode) else None,
        )
    return state


def _argv(
    tmp_path: Path, action: str, host: str, condition: str | None, *, dry_run: bool
) -> list[str]:
    argv = ["schedule", action, "--host", host]
    argv += ["--overlay-root", str(tmp_path / "unit-roots")]
    if condition is not None:
        argv += ["--condition", condition]
    if dry_run:
        argv.append("--dry-run")
    return argv


def _unit_files(tmp_path: Path) -> list[str]:
    return [str(p) for p in sorted((tmp_path / "home").rglob("*")) if p.is_file()]


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Runner:
    runner = _Runner()
    monkeypatch.setattr(runtime_lab_alarm, "load_overlay", _overlay)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OMNI_HOME", str(tmp_path / "registry"))
    # The default runner is bound at definition time, so it is replaced there.
    monkeypatch.setitem(LabAlarmScheduler.__init__.__kwdefaults__, "run", runner)
    python = tmp_path / "registry/examplepkg/.venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    return runner


def _main(
    tmp_path: Path, action: str, host: str, condition: str | None, *, dry_run: bool
) -> int:
    return runtime_lab_alarm.main(
        _argv(tmp_path, action, host, condition, dry_run=dry_run)
    )


@pytest.mark.parametrize("condition", _CONDITIONS)
@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("action", ["install", "uninstall", "run-now"])
def test_schedule_dry_run_acts_on_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recorder: _Runner,
    action: str,
    host: str,
    condition: str | None,
) -> None:
    if action != "install":
        assert _main(tmp_path, "install", host, condition, dry_run=False) == 0
    recorder.commands.clear()
    capsys.readouterr()
    _age(tmp_path)
    before = _snapshot(tmp_path)

    assert _main(tmp_path, action, host, condition, dry_run=True) == 0

    assert recorder.commands == []
    assert _snapshot(tmp_path) == before
    named = capsys.readouterr().out

    # Control: the same action live reaches the recorder, and the dry output named each of its commands and files.
    files_before = _unit_files(tmp_path)
    assert _main(tmp_path, action, host, condition, dry_run=False) == 0
    assert recorder.commands
    for command in recorder.commands:
        assert f"would run: {' '.join(command)}\n" in named
    changed = set(files_before) ^ set(_unit_files(tmp_path))
    assert changed or action == "run-now"
    verb = {"install": "would write", "uninstall": "would remove"}
    for path in changed:
        assert f"{verb[action]}: {path}\n" in named


@pytest.mark.parametrize("host", _HOSTS)
def test_schedule_dry_run_acts_on_nothing_and_names_no_absent_file_on_uninstall(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recorder: _Runner,
    host: str,
) -> None:
    assert _main(tmp_path, "uninstall", host, None, dry_run=True) == 0
    assert recorder.commands == []
    assert "would remove" not in capsys.readouterr().out
    assert not (tmp_path / "home").exists()


@pytest.mark.parametrize("content", ["differs", "equal"])
@pytest.mark.parametrize("host", _HOSTS)
@pytest.mark.parametrize("action", ["install", "uninstall", "run-now"])
def test_schedule_dry_run_acts_on_nothing_over_an_installed_unit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recorder: _Runner,
    action: str,
    host: str,
    content: str,
) -> None:
    """``equal`` leaves what install wrote, so a rewrite of the same bytes is in reach."""
    assert _main(tmp_path, "install", host, None, dry_run=False) == 0

    unit_files = _unit_files(tmp_path)
    assert unit_files
    if content == "differs":
        for path in unit_files:
            Path(path).write_text("older unit\n", encoding="utf-8")

    recorder.commands.clear()
    capsys.readouterr()
    _age(tmp_path)
    before = _snapshot(tmp_path)

    assert _main(tmp_path, action, host, None, dry_run=True) == 0

    assert recorder.commands == []
    assert _snapshot(tmp_path) == before
    out = capsys.readouterr().out
    assert "would run: " in out
    for path in unit_files:
        if action == "uninstall":
            assert f"would remove: {path}\n" in out
        elif action == "install" and content == "differs":
            assert f"would write: {path}\n" in out
        elif action == "install":
            assert f"{Path(path).name} unchanged\n" in out
            assert f"would write: {path}\n" not in out


@pytest.mark.parametrize("action", ["install", "uninstall", "run-now"])
def test_schedule_dry_run_acts_on_nothing_and_still_refuses_an_unknown_host(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    recorder: _Runner,
    action: str,
) -> None:
    assert _main(tmp_path, action, "example-unknown", None, dry_run=True) == 1
    assert (
        "not in the node_lab_alarm overlay's schedule hosts" in capsys.readouterr().err
    )
    assert recorder.commands == []
