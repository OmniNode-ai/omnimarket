# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A unit that runs pytest keeps the temporary folder of a failed test only (OMN-28167).

Each case drives the real runner over a ``file://`` origin, so the pytest it
starts is the one the unit's call starts, and then reads the folders left under
that run's temporary root.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit

_PASSING = """
def test_passes(tmp_path):
    (tmp_path / "wrote").write_text("x")
"""
_FAILING = """
def test_fails(tmp_path):
    (tmp_path / "wrote").write_text("x")
    assert False
"""


@pytest.fixture
def temproot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "temproot"
    root.mkdir()
    monkeypatch.setenv("PYTEST_DEBUG_TEMPROOT", str(root))
    for name in ("PYTEST_ADDOPTS", "OMNI_HOME"):
        monkeypatch.delenv(name, raising=False)
    return root


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _run_unit(
    tmp_path: Path,
    files: dict[str, str],
    *,
    prefix: tuple[str, ...] = (),
    extra: tuple[str, ...] = (),
) -> int | None:
    origin = tmp_path / "origin" / "OmniNode-ai" / "sample.git"
    origin.mkdir(parents=True)
    _git(origin, "init", "-q")
    for name, content in files.items():
        (origin / name).write_text(content, encoding="utf-8")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-q", "-m", "seed")
    request = ModelLabWorkUnitRequest(
        work_unit_id="lw-retention-28167",
        target_host="h1",
        repo="OmniNode-ai/sample",
        commit_sha=_git(origin, "rev-parse", "HEAD"),
        argv=[
            *prefix,
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:randomly",
            *extra,
        ],
        lane="lane-x",
    )
    executor = LocalShellLabWorkExecutor(
        work_root=tmp_path / "work", url_base=f"file://{tmp_path / 'origin'}"
    )
    receipt = executor.run(request, "h1")
    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    return receipt.exit_code


def _kept(temproot: Path) -> list[str]:
    """Names of the per-test folders still under the run's temporary root."""
    return sorted(
        path.parent.name.rstrip("0123456789")
        for path in temproot.glob("pytest-of-*/pytest-[0-9]*/*/wrote")
        if not path.parent.is_symlink()
    )


def test_passed_tests_folder_is_removed_and_failed_tests_folder_stays(
    tmp_path: Path, temproot: Path
) -> None:
    exit_code = _run_unit(
        tmp_path, {"pytest.ini": "[pytest]\n", "test_s.py": _PASSING + _FAILING}
    )
    assert exit_code == 1
    assert _kept(temproot) == ["test_fails"]


def test_run_with_every_test_passing_leaves_no_folder(
    tmp_path: Path, temproot: Path
) -> None:
    assert _run_unit(tmp_path, {"pytest.ini": "[pytest]\n", "test_s.py": _PASSING}) == 0
    assert _kept(temproot) == []


@pytest.mark.parametrize(
    ("ini", "prefix", "extra"),
    [
        ("[pytest]\ntmp_path_retention_policy = all\n", (), ()),
        ("[pytest]\n", (), ("-o", "tmp_path_retention_policy=all")),
        (
            "[pytest]\n",
            ("env", "PYTEST_ADDOPTS=-o tmp_path_retention_policy=all"),
            (),
        ),
    ],
    ids=["repository-config", "argv", "unit-environment"],
)
def test_run_that_sets_its_own_value_keeps_it(
    tmp_path: Path,
    temproot: Path,
    ini: str,
    prefix: tuple[str, ...],
    extra: tuple[str, ...],
) -> None:
    exit_code = _run_unit(
        tmp_path,
        {"pytest.ini": ini, "test_s.py": _PASSING},
        prefix=prefix,
        extra=extra,
    )
    assert exit_code == 0
    assert _kept(temproot) == ["test_passes"]


def test_caller_addopts_are_kept_beside_the_retention_setting(
    tmp_path: Path, temproot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ``addopts`` the serving process already holds still reaches pytest."""
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k passes")
    exit_code = _run_unit(
        tmp_path, {"pytest.ini": "[pytest]\n", "test_s.py": _PASSING + _FAILING}
    )
    assert exit_code == 0
    assert _kept(temproot) == []
