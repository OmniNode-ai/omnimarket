# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28167 -- a lab work unit completes its mirror's history before it runs.

Every unit of a repository shares one bare mirror. A fetch with a depth limit
run inside any unit's tree marks the whole mirror shallow, and a mirror can also
hold a commit without its parents. The unit's command counts the commits it can
walk, so a cut history is seen as a wrong number or a git error.

Real git throughout; ``file://`` stands for the remote.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from collections.abc import Iterator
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


def _git(*args: str, cwd: Path, stdin: str | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        input=stdin,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(f"{name}\n")
    _git("add", name, cwd=repo)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", name, cwd=repo)
    return _git("rev-parse", "HEAD", cwd=repo)


@pytest.fixture(autouse=True)
def no_registry_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMNI_HOME", raising=False)


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    repo = tmp_path / "origin" / "OmniNode-ai" / "demo"
    repo.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=repo)
    for name in ("first.py", "second.py", "third.py"):
        _commit(repo, name)
    (repo.parent / "demo.git").symlink_to(repo / ".git")
    return repo


def _run(
    root: Path, sha: str, *, reachable: bool = True, unit: str = "lw-whole-0001"
) -> ModelLabWorkUnitReceipt:
    request = ModelLabWorkUnitRequest.model_validate(
        {
            "work_unit_id": unit,
            "target_host": "pool-host",
            "repo": "OmniNode-ai/demo",
            "commit_sha": sha,
            "argv": ["git", "rev-list", "--count", "HEAD"],
            "kind": "test",
            "lane": "test-lane",
        }
    )
    base = root / ("origin" if reachable else "no-such-remote")
    runner = LocalShellLabWorkExecutor(root / "work", url_base=f"file://{base}")
    return runner.run(request, "pool-host")


def _mirror(root: Path) -> Path:
    return root / "work" / "repos" / "demo.git"


def _cut(root: Path, origin: Path, sha: str) -> None:
    """What a unit's own command does: one fetch with a depth limit."""
    _git("fetch", "-q", "--depth=1", f"file://{origin}", sha, cwd=_mirror(root))
    assert (_mirror(root) / "shallow").exists()


def _tip_without_parents(root: Path, origin: Path, sha: str) -> None:
    """A mirror that holds the commit and its files but none of its parents."""
    mirror = _mirror(root)
    mirror.parent.mkdir(parents=True)
    _git("init", "--bare", "-q", str(mirror), cwd=mirror.parent)
    body = _git("cat-file", "commit", sha, cwd=origin) + "\n"
    assert (
        _git("hash-object", "-t", "commit", "-w", "--stdin", cwd=mirror, stdin=body)
        == sha
    )


def test_a_mirror_cut_short_is_completed_before_the_unit_runs(
    tmp_path: Path, origin: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    assert _run(tmp_path, sha).output_tail.strip() == "3"
    _cut(tmp_path, origin, sha)

    receipt = _run(tmp_path, sha, unit="lw-whole-0002")

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.output_tail.strip() == "3"
    assert not (_mirror(tmp_path) / "shallow").exists()
    assert "mirror history was completed" in receipt.detail


def test_a_commit_held_without_its_parents_is_fetched_again(
    tmp_path: Path, origin: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    _tip_without_parents(tmp_path, origin, sha)

    receipt = _run(tmp_path, sha)

    assert receipt.exit_code == 0, receipt.output_tail
    assert receipt.output_tail.strip() == "3"
    assert "mirror history was completed" in receipt.detail


@pytest.mark.parametrize("fault", ["shallow", "no_parents"])
def test_a_history_that_cannot_be_completed_refuses_the_unit(
    tmp_path: Path, origin: Path, fault: str
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    if fault == "shallow":
        assert _run(tmp_path, sha).exit_code == 0
        _cut(tmp_path, origin, sha)
    else:
        _tip_without_parents(tmp_path, origin, sha)

    receipt = _run(tmp_path, sha, reachable=False, unit="lw-whole-0003")

    assert receipt.status is EnumLabWorkUnitStatus.INFRA_ERROR, receipt.output_tail
    assert receipt.exit_code is None
    assert f"mirror history of {sha[:12]}" in receipt.detail
    expected = "cut short" if fault == "shallow" else "objects missing"
    assert expected in receipt.detail


def test_a_cut_on_another_branch_is_completed_too(tmp_path: Path, origin: Path) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    _git("checkout", "-q", "--orphan", "side", cwd=origin)
    _commit(origin, "side.py")
    side = _commit(origin, "side_too.py")
    assert _run(tmp_path, sha).exit_code == 0
    _cut(tmp_path, origin, side)

    receipt = _run(tmp_path, sha, unit="lw-whole-0004")

    assert receipt.output_tail.strip() == "3", receipt.detail
    assert not (_mirror(tmp_path) / "shallow").exists()


def test_a_cut_outside_the_unit_history_does_not_refuse_it(
    tmp_path: Path, origin: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    _git("checkout", "-q", "--orphan", "other", cwd=origin)
    _commit(origin, "alone.py")
    other = _commit(origin, "alone_too.py")
    assert _run(tmp_path, sha).exit_code == 0
    _cut(tmp_path, origin, other)

    receipt = _run(tmp_path, sha, reachable=False, unit="lw-whole-0005")

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.output_tail.strip() == "3"
    assert "mirror is still shallow outside this commit" in receipt.detail


def test_a_boundary_the_remote_lacks_does_not_stop_the_unit_history(
    tmp_path: Path, origin: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    _git("checkout", "-qb", "gone", "HEAD~1", cwd=origin)
    gone = _commit(origin, "gone.py")
    assert _run(tmp_path, sha).exit_code == 0
    _cut(tmp_path, origin, gone)
    _cut(tmp_path, origin, sha)
    _git("checkout", "-q", "main", cwd=origin)
    _git("branch", "-qD", "gone", cwd=origin)
    _git("reflog", "expire", "--expire=now", "--all", cwd=origin)
    _git("gc", "-q", "--prune=now", cwd=origin)

    receipt = _run(tmp_path, sha, unit="lw-whole-0006")

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.output_tail.strip() == "3"


def test_two_units_at_once_both_see_the_whole_history(
    tmp_path: Path, origin: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    assert _run(tmp_path, sha).exit_code == 0
    _cut(tmp_path, origin, sha)

    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(
            pool.map(
                lambda unit: _run(tmp_path, sha, unit=unit),
                ("lw-whole-0007", "lw-whole-0008"),
            )
        )

    assert [r.output_tail.strip() for r in receipts] == ["3", "3"], [
        r.detail for r in receipts
    ]


def test_a_whole_mirror_is_not_fetched(tmp_path: Path, origin: Path) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    assert _run(tmp_path, sha).exit_code == 0
    shutil.rmtree(tmp_path / "origin")

    receipt = _run(tmp_path, sha, reachable=False, unit="lw-whole-0009")

    assert receipt.status is EnumLabWorkUnitStatus.COMPLETED, receipt.detail
    assert receipt.output_tail.strip() == "3"
    assert "mirror" not in receipt.detail


def test_a_broken_commit_a_ref_points_at_is_still_fetched(
    tmp_path: Path, origin: Path
) -> None:
    # Git takes a commit under a ref as already held, so a plain fetch adds nothing.
    sha = _git("rev-parse", "HEAD", cwd=origin)
    _tip_without_parents(tmp_path, origin, sha)
    ref = _mirror(tmp_path) / "refs" / "heads" / "held"
    ref.write_text(f"{sha}\n")

    receipt = _run(tmp_path, sha)

    assert receipt.exit_code == 0, receipt.detail
    assert receipt.output_tail.strip() == "3"


def test_a_commit_graph_does_not_hide_missing_history(
    tmp_path: Path, origin: Path
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    root_commit = _git("rev-parse", "HEAD~2", cwd=origin)
    assert _run(tmp_path, sha).exit_code == 0
    mirror = _mirror(tmp_path)
    # Loose objects, so that one commit can be removed from under the graph.
    for pack in list((mirror / "objects" / "pack").glob("*.pack")):
        data = pack.read_bytes()
        for other in list(pack.parent.glob(f"{pack.stem}.*")):
            other.unlink()
        subprocess.run(
            ["git", "unpack-objects", "-q"],
            cwd=mirror,
            input=data,
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    _git("update-ref", "refs/heads/graphed", sha, cwd=mirror)
    _git("commit-graph", "write", "--reachable", cwd=mirror)
    _git("update-ref", "-d", "refs/heads/graphed", cwd=mirror)
    (mirror / "objects" / root_commit[:2] / root_commit[2:]).unlink()

    receipt = _run(tmp_path, sha, reachable=False, unit="lw-whole-0010")

    assert receipt.status is EnumLabWorkUnitStatus.INFRA_ERROR, receipt.output_tail
    assert "objects missing" in receipt.detail


def test_the_mirror_is_completed_under_the_setup_lock(
    tmp_path: Path, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = _git("rev-parse", "HEAD", cwd=origin)
    assert _run(tmp_path, sha).exit_code == 0
    _cut(tmp_path, origin, sha)
    runner = LocalShellLabWorkExecutor(
        tmp_path / "work", url_base=f"file://{tmp_path / 'origin'}"
    )
    held: list[bool] = []
    unshallowed_under_lock: list[bool] = []
    real_lock, real_git = runner._cache_setup_lock, runner._git

    @contextlib.contextmanager
    def lock(bare: Path) -> Iterator[None]:
        with real_lock(bare):
            held.append(True)
            try:
                yield
            finally:
                held.pop()

    def git(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if "--unshallow" in args:
            unshallowed_under_lock.append(bool(held))
        return real_git(*args, env=env)

    monkeypatch.setattr(runner, "_cache_setup_lock", lock)
    monkeypatch.setattr(runner, "_git", git)
    request = ModelLabWorkUnitRequest.model_validate(
        {
            "work_unit_id": "lw-whole-0011",
            "target_host": "pool-host",
            "repo": "OmniNode-ai/demo",
            "commit_sha": sha,
            "argv": ["git", "rev-list", "--count", "HEAD"],
            "kind": "test",
            "lane": "test-lane",
        }
    )

    assert runner.run(request, "pool-host").exit_code == 0
    assert unshallowed_under_lock == [True]
