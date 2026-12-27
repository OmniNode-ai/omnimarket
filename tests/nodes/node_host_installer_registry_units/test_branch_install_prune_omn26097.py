# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An install removes the unit's superseded branch-install revision folders (OMN-26097 AC7).

Each branch install is one clone per revision under ``.onex_state/branch-installs/<unit>/<revision>/``. After a
successful install only the folders that an install record, a rendered unit file, the kept previous copy or a live
process names remain, plus the number of extra revisions the node contract declares.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.handlers.lock_environment import make_read_only, remove_tree
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
)
from tests.nodes.node_host_installer_registry_units.test_branch_install_from_lane import (
    PROBE_UNIT,
    Lane,
    _installs,
    _request,
    _unit_dir,
)
from tests.nodes.node_host_installer_registry_units.test_overlay_env_probe_unit import (
    HANDLER,
    linux_host,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units_systemd import (
    Recorder,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("linux_host")]

__all__ = ["linux_host"]

ORPHAN = "0123456789ab"


def _unit_installs(tmp_path: Path) -> Path:
    return _installs(tmp_path) / PROBE_UNIT


def _folder(tmp_path: Path, name: str) -> Path:
    folder = _unit_installs(tmp_path) / name
    (folder / "omnimarket").mkdir(parents=True)
    return folder


def _install(tmp_path: Path, handler: HandlerRegistryUnits | None = None) -> str:
    """One successful install of the pushed branch; returns the revision folder name."""
    handler = handler or HandlerRegistryUnits(Recorder())
    result = handler.handle(_request(tmp_path))
    assert result.status == "success", result.stderr
    return Path(result.project).parent.name


def _names(tmp_path: Path) -> set[str]:
    return {entry.name for entry in _unit_installs(tmp_path).iterdir()}


def test_a_second_and_third_install_leave_only_referenced_revision_folders(
    tmp_path: Path,
) -> None:
    lane = Lane(tmp_path)
    first = _install(tmp_path)
    _folder(tmp_path, ORPHAN)
    lane.push("print('fix 2')\n")
    second = _install(tmp_path)
    # The kept previous copy (rollback) still names the first; the folder nothing names is gone.
    assert _names(tmp_path) == {first, second}

    lane.push("print('fix 3')\n")
    third = _install(tmp_path)
    assert _names(tmp_path) == {second, third}


def test_rollback_after_a_prune_still_finds_its_checkout(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    handler = HandlerRegistryUnits(Recorder())
    _install(tmp_path, handler)
    lane.push("print('fix 2')\n")
    second = _install(tmp_path, handler)
    lane.push("print('fix 3')\n")
    _install(tmp_path, handler)

    back = handler.handle(_request(tmp_path, mode="rollback", branch=""))
    assert back.status == "success", back.stderr
    service = next(_unit_dir(tmp_path).glob("*.service")).read_text(encoding="utf-8")
    assert second in service
    assert (_unit_installs(tmp_path) / second / "omnimarket").is_dir()


def test_folders_named_by_another_record_or_unit_file_are_kept(
    tmp_path: Path,
) -> None:
    Lane(tmp_path)
    by_record = _folder(tmp_path, "aaaaaaaaaaaa")
    by_unit_file = _folder(tmp_path, "bbbbbbbbbbbb")
    other = tmp_path / "omni" / ".onex_state" / "other"
    other.mkdir(parents=True)
    (other / "other.installed.json").write_text(
        json.dumps({"project": str(by_record / "omnimarket")}), encoding="utf-8"
    )
    _unit_dir(tmp_path).mkdir(parents=True)
    (_unit_dir(tmp_path) / "other.service").write_text(
        f'ExecStart=uv run "--project" "{by_unit_file}/omnimarket"\n', encoding="utf-8"
    )
    installed = _install(tmp_path)
    assert _names(tmp_path) == {installed, by_record.name, by_unit_file.name}


def test_a_folder_a_live_process_holds_is_kept(tmp_path: Path) -> None:
    Lane(tmp_path)
    held = _folder(tmp_path, "cccccccccccc")
    holder = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        cwd=held / "omnimarket",
        stdin=subprocess.PIPE,
    )
    try:
        installed = _install(tmp_path)
        assert _names(tmp_path) == {installed, held.name}
    finally:
        holder.communicate()


def test_nothing_is_removed_when_a_record_cannot_be_read(tmp_path: Path) -> None:
    Lane(tmp_path)
    _folder(tmp_path, ORPHAN)
    other = tmp_path / "omni" / ".onex_state" / "other"
    other.mkdir(parents=True)
    (other / "other.installed.json").write_text("{not json", encoding="utf-8")
    result = HandlerRegistryUnits(Recorder()).handle(_request(tmp_path))
    assert result.status == "success", result.stderr
    assert ORPHAN in _names(tmp_path)
    assert "no superseded revision folder was removed" in result.stdout


def test_symlinks_their_targets_and_other_units_are_never_touched(
    tmp_path: Path,
) -> None:
    Lane(tmp_path)
    outside = tmp_path / "outside"
    (outside / "keep").mkdir(parents=True)
    _unit_installs(tmp_path).mkdir(parents=True)
    os.symlink(outside, _unit_installs(tmp_path) / "dddddddddddd")
    neighbour = _installs(tmp_path) / "another-unit" / ORPHAN
    neighbour.mkdir(parents=True)
    installed = _install(tmp_path)
    assert _names(tmp_path) == {installed, "dddddddddddd"}
    assert (outside / "keep").is_dir()
    assert neighbour.is_dir()


def test_the_declared_number_of_extra_revisions_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{HANDLER}.load_extra_branch_revisions", lambda: 1)
    Lane(tmp_path)
    for age, name in enumerate(("eeeeeeeeeeee", "ffffffffffff"), start=1):
        folder = _folder(tmp_path, name)
        stamp = 1_000_000_000 - age
        os.utime(folder, (stamp, stamp))
    installed = _install(tmp_path)
    assert _names(tmp_path) == {installed, "eeeeeeeeeeee"}


def test_a_dry_run_and_a_refused_install_remove_nothing(tmp_path: Path) -> None:
    Lane(tmp_path)
    _folder(tmp_path, ORPHAN)
    handler = HandlerRegistryUnits(Recorder())
    assert handler.handle(_request(tmp_path, mode="dry-run")).status == "success"
    refused = HandlerRegistryUnits(Recorder(fail="restart")).handle(_request(tmp_path))
    assert refused.status == "failure"
    assert ORPHAN in _names(tmp_path)


def test_a_revision_folder_holding_a_read_only_environment_is_removed(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "revision"
    environment = folder / ".venvs" / "f" / "lib"
    environment.mkdir(parents=True)
    (environment / "module.py").write_text("", encoding="utf-8")
    make_read_only(folder / ".venvs" / "f")
    remove_tree(folder)
    assert not folder.exists()
