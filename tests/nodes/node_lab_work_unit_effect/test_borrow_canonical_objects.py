# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28212 -- a lab work unit's bare cache borrows the canonical clone's objects.

The host keeps a canonical clone of each repository under ``OMNI_HOME``. The
runner lists its ``objects`` directory in the bare cache's alternates before it
looks for the sha, so a sha the clone holds is not fetched.

Every "not fetched" case points the runner at a ``url_base`` that does not
exist: a unit that completes there asked the remote for nothing.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_lab_work_unit_effect import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(f"{name}\n")
    _git("add", name, cwd=repo)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", name, cwd=repo)
    return _git("rev-parse", "HEAD", cwd=repo)


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    repo = tmp_path / "origin" / "OmniNode-ai" / "demo"
    repo.mkdir(parents=True)
    _git("init", "-q", cwd=repo)
    _commit(repo, "first.py")
    _commit(repo, "second.py")
    (repo.parent / "demo.git").symlink_to(repo / ".git")
    return repo


@pytest.fixture
def registry_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "registry"
    home.mkdir()
    monkeypatch.setenv("OMNI_HOME", str(home))
    return home


def _clone(origin: Path, registry_root: Path, *options: str) -> Path:
    clone = registry_root / "demo"
    _git("clone", "-q", *options, f"file://{origin}", str(clone), cwd=registry_root)
    return clone


def _run(
    root: Path, sha: str, *, reachable: bool, unit: str = "lw-borrow-0001"
) -> ModelLabWorkUnitReceipt:
    request = ModelLabWorkUnitRequest.model_validate(
        {
            "work_unit_id": unit,
            "target_host": "pool-host",
            "repo": "OmniNode-ai/demo",
            "commit_sha": sha,
            "argv": ["git", "rev-list", "--count", "HEAD"],
            "timeout_seconds": 60,
            "lane": "test-lane",
        }
    )
    base = root / ("origin" if reachable else "no-such-remote")
    runner = LocalShellLabWorkExecutor(root / "work", url_base=f"file://{base}")
    return runner.run(request, "pool-host")


def _alternates(root: Path) -> list[str]:
    path = root / "work" / "repos" / "demo.git" / "objects" / "info" / "alternates"
    return path.read_text().splitlines() if path.exists() else []


def test_a_sha_the_canonical_clone_holds_is_checked_out_without_a_fetch(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    sha = _git("rev-parse", "HEAD", cwd=origin)

    receipt = _run(tmp_path, sha, reachable=False)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.output_tail.strip() == "2"
    assert _alternates(tmp_path) == [str(clone / ".git" / "objects")]


def test_an_existing_alternate_is_kept_and_the_clone_is_listed_once(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    sha = _git("rev-parse", "HEAD", cwd=origin)
    other = tmp_path / "other.git"
    _git("init", "--bare", "-q", str(other), cwd=tmp_path)
    bare = tmp_path / "work" / "repos" / "demo.git"
    bare.parent.mkdir(parents=True)
    _git("init", "--bare", "-q", str(bare), cwd=tmp_path)
    # No trailing newline: an appended entry must not join this line.
    (bare / "objects" / "info" / "alternates").write_text(str(other / "objects"))

    for unit in ("lw-borrow-0002", "lw-borrow-0003"):
        receipt = _run(tmp_path, sha, reachable=False, unit=unit)
        assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail

    assert _alternates(tmp_path) == [
        str(other / "objects"),
        str(clone / ".git" / "objects"),
    ]


def test_no_canonical_clone_changes_nothing_and_fetches(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)

    receipt = _run(tmp_path, sha, reachable=True)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert _alternates(tmp_path) == []


def test_a_shallow_clone_is_not_borrowed_by_a_cache_without_its_history(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    _clone(origin, registry_root, "--depth", "1")
    sha = _git("rev-parse", "HEAD", cwd=origin)

    receipt = _run(tmp_path, sha, reachable=True)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.output_tail.strip() == "2"
    assert _alternates(tmp_path) == []


def test_a_shallow_clone_is_borrowed_by_a_cache_that_holds_its_history(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    held = _git("rev-parse", "HEAD", cwd=origin)
    assert _run(tmp_path, held, reachable=True).exit_code == 0
    newer = _commit(origin, "third.py")
    clone = _clone(origin, registry_root, "--depth", "2")

    receipt = _run(tmp_path, newer, reachable=False, unit="lw-borrow-0004")

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.output_tail.strip() == "3"
    assert _alternates(tmp_path) == [str(clone / ".git" / "objects")]
