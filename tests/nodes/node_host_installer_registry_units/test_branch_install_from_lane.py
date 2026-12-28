# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane installs a registry_module_tick unit from a pushed branch with one command (OMN-22171 AC6).

A lane can only check out under ``omni_worktrees`` (or runs in a linked worktree), and the installer refuses both as a
unit project (OMN-26549), so a lane could not install its branch before merge. The ``branch`` request field makes the
installer itself create a standalone clone under ``<registry_root>/.onex_state/branch-installs`` at the pushed branch's
commit and install the unit from it. Every test here runs real git; only systemctl and uv are recorded.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)
from omnimarket.nodes.node_host_installer_registry_units.runtime_registry_units_cli import (
    build_request,
)
from tests.nodes.node_host_installer_registry_units.test_overlay_env_probe_unit import (
    ENTRY,
    linux_host,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units_systemd import (
    Recorder,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("linux_host")]

__all__ = ["linux_host"]

PROBE_UNIT = "overlay-env-probe-systemd"
BRANCH = "omn-1-fix"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(tree: Path, content: str) -> str:
    (tree / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    (tree / ENTRY).write_text(content, encoding="utf-8")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "x")
    return _git(tree, "rev-parse", "HEAD")


class Lane:
    """A canonical clone under the registry root and a lane worktree of it that has pushed ``BRANCH``."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "omni"
        self.clone = self.root / "omnimarket"
        self.clone.mkdir(parents=True)
        _git(self.clone, "init", "-q", "-b", "dev")
        _commit(self.clone, "print('dev')\n")
        self.tree = self.root / "omni_worktrees" / "lane-1" / "omnimarket"
        _git(self.clone, "worktree", "add", "-q", "-b", BRANCH, str(self.tree))
        self.revision = self.push("print('fix')\n")

    def push(self, content: str) -> str:
        """Commit in the lane worktree and move the remote-tracking ref, as ``git push`` does."""
        revision = _commit(self.tree, content)
        _git(self.clone, "update-ref", f"refs/remotes/origin/{BRANCH}", revision)
        return revision


def _request(tmp_path: Path, **fields: object) -> ModelRegistryUnitsRequest:
    return ModelRegistryUnitsRequest.model_validate(
        {
            "unit": PROBE_UNIT,
            "home": str(tmp_path / "home"),
            "registry_root": str(tmp_path / "omni"),
            "branch": BRANCH,
            "mode": "install",
            "path_overrides": {
                "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "skill_roots"),
                "LAB_WORK_HOST_NAME": "test-host",
            },
            **fields,
        }
    )


def _unit_dir(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".config" / "systemd" / "user"


def _installs(tmp_path: Path) -> Path:
    return tmp_path / "omni" / ".onex_state" / "branch-installs"


def test_golden_branch_install_from_lane_runs_a_checkout_that_outlives_the_lane(
    tmp_path: Path,
) -> None:
    lane = Lane(tmp_path)
    result = HandlerRegistryUnits(Recorder()).handle(_request(tmp_path))
    assert result.status == "success", result.stderr

    project = Path(result.project)
    assert _installs(tmp_path) in project.parents
    assert not result.project_is_canonical
    assert result.revision == lane.revision
    record = json.loads(Path(result.record).read_text(encoding="utf-8"))
    assert record["revision"] == lane.revision
    assert record["branch"] == BRANCH
    assert record["project"] == str(project)
    assert record["branch_install"]["expires_at"], "the host reconcile must not undo it"
    service = next(_unit_dir(tmp_path).glob("*.service")).read_text(encoding="utf-8")
    assert f'"--project" "{project}"' in service
    assert "omni_worktrees" not in service

    # The lane ends: its worktree goes away and the installed checkout is still a whole repository at the revision.
    shutil.rmtree(lane.root / "omni_worktrees")
    _git(lane.clone, "worktree", "prune")
    assert (project / ".git").is_dir()
    assert _git(project, "rev-parse", "HEAD") == lane.revision
    assert (project / ENTRY).read_text(encoding="utf-8") == "print('fix')\n"


def test_branch_install_from_lane_again_keeps_the_previous_checkout_for_rollback(
    tmp_path: Path,
) -> None:
    lane = Lane(tmp_path)
    handler = HandlerRegistryUnits(Recorder())
    first = handler.handle(_request(tmp_path))
    second_revision = lane.push("print('fix 2')\n")
    second = handler.handle(_request(tmp_path))
    assert second.status == "success", second.stderr
    assert second.revision == second_revision
    assert first.project != second.project
    assert _git(Path(first.project), "rev-parse", "HEAD") == first.revision

    third = handler.handle(_request(tmp_path))
    assert third.status == "success", third.stderr
    assert third.project == second.project


def test_branch_install_from_lane_dry_run_writes_nothing(tmp_path: Path) -> None:
    lane = Lane(tmp_path)
    result = HandlerRegistryUnits(Recorder()).handle(_request(tmp_path, mode="dry-run"))
    assert result.status == "success", result.stderr
    assert lane.revision in result.stdout
    assert result.revision == lane.revision
    assert not _installs(tmp_path).exists()
    assert not _unit_dir(tmp_path).exists()


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"branch": "never-pushed"}, "has no pushed branch"),
        ({"expected_revision": "0" * 40}, "not the expected revision"),
        ({"mode": "uninstall"}, "install or dry-run"),
        ({"unit": "floor-alarm"}, "declares no project path override"),
    ],
)
def test_branch_install_from_lane_refusals(
    tmp_path: Path, fields: dict[str, object], reason: str
) -> None:
    Lane(tmp_path)
    result = HandlerRegistryUnits(Recorder()).handle(_request(tmp_path, **fields))
    assert result.status == "failure"
    assert reason in result.stderr
    assert not _installs(tmp_path).exists()
    assert not _unit_dir(tmp_path).exists()


def test_branch_install_from_lane_refuses_a_branch_without_the_entry_file(
    tmp_path: Path,
) -> None:
    lane = Lane(tmp_path)
    _git(lane.tree, "rm", "-q", ENTRY)
    _git(lane.tree, "commit", "-q", "-m", "drop")
    _git(
        lane.clone,
        "update-ref",
        f"refs/remotes/origin/{BRANCH}",
        _git(lane.tree, "rev-parse", "HEAD"),
    )
    result = HandlerRegistryUnits(Recorder()).handle(_request(tmp_path))
    assert result.status == "failure"
    assert ENTRY in result.stderr
    assert not _installs(tmp_path).exists()
    assert not _unit_dir(tmp_path).exists()


def test_branch_install_from_lane_and_project_path_are_exclusive(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="branch and project_path"):
        _request(tmp_path, project_path=str(tmp_path / "somewhere"))


@pytest.mark.parametrize("branch", ["-upload-pack=x", "a b", "a..b", "a/", "@{1}"])
def test_branch_install_from_lane_refuses_a_name_git_would_not_take(
    tmp_path: Path, branch: str
) -> None:
    with pytest.raises(ValueError, match="string_pattern_mismatch"):
        _request(tmp_path, branch=branch)


def test_branch_install_from_lane_is_one_command_line_option(tmp_path: Path) -> None:
    request = build_request(
        [PROBE_UNIT, "--install", "--branch", BRANCH],
        {"OMNI_HOME": str(tmp_path)},
        str(tmp_path / "home"),
    )
    assert request.branch == BRANCH
    assert request.mode == "install"
