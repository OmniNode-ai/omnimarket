# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28415 -- a lab work unit's bare cache holds the canonical clone's tags.

The host keeps a canonical clone of each repository under ``OMNI_HOME``. Before
a unit's command starts, the runner copies every tag from that clone -- by its
path only -- into the unit's bare cache, which is shared by units. A tag moved
in the clone moves in the copy on the next unit.

When the clone is missing or git cannot read it, the unit still runs and the
receipt records that the canonical clone tags were not read.
"""

from __future__ import annotations

import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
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
    root: Path,
    sha: str,
    *,
    reachable: bool,
    unit: str = "lw-tags-0001",
    argv: list[str] | None = None,
) -> ModelLabWorkUnitReceipt:
    request = ModelLabWorkUnitRequest.model_validate(
        {
            "work_unit_id": unit,
            "target_host": "pool-host",
            "repo": "OmniNode-ai/demo",
            "commit_sha": sha,
            "argv": argv if argv is not None else ["git", "tag", "-l"],
            "timeout_seconds": 60,
            "lane": "test-lane",
        }
    )
    base = root / ("origin" if reachable else "no-such-remote")
    runner = LocalShellLabWorkExecutor(root / "work", url_base=f"file://{base}")
    return runner.run(request, "pool-host")


def _tag_names(receipt: ModelLabWorkUnitReceipt) -> list[str]:
    return receipt.output_tail.splitlines()


def _tag_clone(clone: Path, origin: Path) -> tuple[str, str]:
    """Tag the clone only: the remote holds none of these."""
    first = _git("rev-parse", "HEAD~1", cwd=origin)
    second = _git("rev-parse", "HEAD", cwd=origin)
    _git("tag", "v-light", first, cwd=clone)
    _git(
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "tag",
        "-a",
        "-m",
        "annotated",
        "v-annotated",
        second,
        cwd=clone,
    )
    return first, second


def test_canonical_tags_are_copied_to_the_unit_copy(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    first, _ = _tag_clone(clone, origin)
    _git("checkout", "-qb", "side", cwd=clone)
    side = _commit(clone, "side.py")
    _git("tag", "v-side", side, cwd=clone)

    receipt = _run(tmp_path, first, reachable=True)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.exit_code == 0, receipt.output_tail
    assert set(_tag_names(receipt)) == {"v-light", "v-annotated", "v-side"}
    assert receipt.detail == ""


def test_canonical_tags_moved_in_the_clone_move_in_the_copy(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    first, second = _tag_clone(clone, origin)

    first_receipt = _run(
        tmp_path,
        first,
        reachable=True,
        unit="lw-tags-0002",
        argv=["git", "rev-parse", "v-light"],
    )
    assert first_receipt.status is EnumLabWorkUnitStatus.COMPLETED, first_receipt.detail
    assert first_receipt.output_tail.strip() == first

    _git("tag", "-f", "v-light", second, cwd=clone)

    second_receipt = _run(
        tmp_path,
        first,
        reachable=True,
        unit="lw-tags-0003",
        argv=["git", "rev-parse", "v-light"],
    )
    assert second_receipt.status is EnumLabWorkUnitStatus.COMPLETED, (
        second_receipt.detail
    )
    assert second_receipt.output_tail.strip() == second


def test_canonical_tags_are_available_to_a_second_unit_on_the_same_copy(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    first, _ = _tag_clone(clone, origin)

    for unit in ("lw-tags-0004", "lw-tags-0005"):
        receipt = _run(tmp_path, first, reachable=True, unit=unit)
        assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
        assert receipt.exit_code == 0
        assert set(_tag_names(receipt)) == {"v-light", "v-annotated"}


def test_canonical_tags_are_seen_by_two_units_started_together(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    first, second = _tag_clone(clone, origin)
    expected = {"v-light", "v-annotated"}
    names = [f"v-many-{index:03d}" for index in range(300)]
    subprocess.run(
        ["git", "update-ref", "--stdin"],
        cwd=clone,
        check=True,
        input="".join(f"create refs/tags/{name} {second}\n" for name in names),
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    expected.update(names)

    barrier = threading.Barrier(2)

    def run_unit(unit: str) -> ModelLabWorkUnitReceipt:
        barrier.wait(timeout=30)
        return _run(tmp_path, first, reachable=True, unit=unit)

    with ThreadPoolExecutor(max_workers=2) as executor:
        receipts = list(executor.map(run_unit, ("lw-tags-0006", "lw-tags-0007")))

    for receipt in receipts:
        assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
        assert receipt.exit_code == 0
        assert set(_tag_names(receipt)) == expected


def test_canonical_tags_are_copied_without_a_fetch_from_an_unreachable_remote(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    first, _ = _tag_clone(clone, origin)

    receipt = _run(tmp_path, first, reachable=False)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.exit_code == 0
    assert set(_tag_names(receipt)) == {"v-light", "v-annotated"}


def test_tags_unread_when_there_is_no_canonical_clone(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)

    receipt = _run(tmp_path, sha, reachable=True)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.exit_code == 0
    assert "canonical clone tags not read" in receipt.detail


def test_tags_unread_when_the_canonical_clone_cannot_be_read(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    sha = _git("rev-parse", "HEAD", cwd=origin)
    (clone / ".git" / "HEAD").write_text("garbage\n")

    receipt = _run(tmp_path, sha, reachable=True)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.exit_code == 0
    assert "canonical clone tags not read" in receipt.detail


def test_tags_unread_when_git_cannot_read_a_tag_of_the_clone(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root)
    sha = _git("rev-parse", "HEAD", cwd=origin)
    (clone / ".git" / "refs" / "tags" / "v-broken").write_text("garbage\n")

    receipt = _run(tmp_path, sha, reachable=True)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.exit_code == 0
    assert "canonical clone tags not read" in receipt.detail


def test_tags_unread_when_the_copy_rejects_tags_of_a_shallow_clone(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    clone = _clone(origin, registry_root, "--depth", "1")
    sha = _git("rev-parse", "HEAD", cwd=origin)
    _git("tag", "v-shallow", sha, cwd=clone)

    receipt = _run(tmp_path, sha, reachable=True)

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.exit_code == 0
    assert _tag_names(receipt) == []
    assert "canonical clone tags not read" in receipt.detail
    assert "v-shallow" in receipt.detail


def test_tags_unread_is_named_on_a_receipt_that_also_reports_its_own_failure(
    tmp_path: Path, origin: Path, registry_root: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)

    receipt = _run(tmp_path, sha, reachable=True, argv=["no-such-command-here"])

    assert receipt.status is EnumLabWorkUnitStatus.INFRA_ERROR
    assert "PATH" in receipt.detail
    assert "canonical clone tags not read" in receipt.detail
