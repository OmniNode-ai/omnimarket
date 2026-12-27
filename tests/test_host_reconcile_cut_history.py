# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reconcile run makes a clone whose history was cut short whole again (OMN-18984).

Every repository here is invented inside the test's own folder.
"""

import fcntl
import os
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.model_host_reconcile import ModelHostReconcileRunResult
from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    run_git,
    setup_workspace,
)

pytestmark = pytest.mark.unit

CUT_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
CUT_AT_TEXT = "2026-01-02T03:04:05Z"
LOCK_NAME = "onex-canonical-clone-sync.lock"


def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The effect test's workspace with three commits and a delegate that moves nothing."""
    root = setup_workspace(tmp_path, monkeypatch)
    seed = tmp_path / "seed"
    for number in ("second", "third"):
        (seed / "tracked").write_text(f"{number}\n")
        run_git(seed, "commit", "-am", number)
    run_git(seed, "push", "origin", "dev")
    for name in ("omnibase_infra", "omnimarket"):
        run_git(root / name, "fetch", "origin", "dev")
        run_git(root / name, "reset", "--hard", "origin/dev")
    (
        root / "omnibase_infra/scripts/runtime_build/reconcile_deploy_clones.sh"
    ).write_text("true\n")
    return root


def extra_clone(tmp_path: Path, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    run_git(tmp_path, "clone", "--quiet", str(tmp_path / "remote.git"), str(path))
    return path


def cut(clone: Path) -> str:
    """Cut the invented clone's history and date the cut; returns the boundary."""
    run_git(clone, "fetch", "--quiet", "--depth=1", "origin", "dev")
    marker = clone / ".git/shallow"
    os.utime(marker, (CUT_AT.timestamp(), CUT_AT.timestamp()))
    return marker.read_text().strip()


def linked_worktrees(tmp_path: Path, clone: Path) -> list[Path]:
    """Two worktrees, each with its own commit on top of the first commit."""
    first = run_git(clone, "rev-list", "--max-parents=0", "origin/dev")
    trees = []
    for name in ("one", "two"):
        tree = tmp_path / f"tree-{name}"
        run_git(clone, "worktree", "add", "--quiet", "-b", name, str(tree), first)
        (tree / name).write_text(f"{name}\n")
        run_git(tree, "add", name)
        run_git(
            tree,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture",
            "commit",
            "-m",
            name,
        )
        (tree / "uncommitted").write_text("keep me\n")
        trees.append(tree)
    (clone / "tracked").write_text("edited, not committed\n")
    return trees


def snapshot(clone: Path, trees: list[Path]) -> object:
    checkouts = [clone, *trees]
    return (
        run_git(clone, "for-each-ref", "refs/heads"),
        run_git(clone, "worktree", "list", "--porcelain"),
        [run_git(path, "rev-parse", "HEAD") for path in checkouts],
        [run_git(path, "symbolic-ref", "HEAD") for path in checkouts],
        [run_git(path, "status", "--porcelain") for path in checkouts],
        [
            {
                file.name: file.read_text()
                for file in sorted(path.iterdir())
                if file.is_file() and file.name != ".git"
            }
            for path in checkouts
        ],
    )


def merge_base(path: Path) -> int:
    return subprocess.run(
        ["git", "-C", str(path), "merge-base", "HEAD", "origin/dev"],
        capture_output=True,
        check=False,
        timeout=30,
        env=scrub_git_location_env(),
    ).returncode


def git_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a recording git in front of the real one for the run under test."""
    real = shutil.which("git")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "git.calls"
    shim = bin_dir / "git"
    shim.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\nexec "{real}" "$@"\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def history_fetches(log: Path) -> list[str]:
    calls = log.read_text().splitlines() if log.exists() else []
    return [line for line in calls if "--unshallow --no-tags" in line]


def run(
    root: Path, mode: str = "repair", **updates: object
) -> ModelHostReconcileRunResult:
    return handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, mode, **updates)
    )


def history_lines(result: ModelHostReconcileRunResult) -> list[str]:
    return [
        line
        for line in result.diagnostics
        if line.startswith(("history cut short: ", "REFUSED history cut short: "))
    ]


def lock_is_free(clone: Path) -> bool:
    for path in (clone / ".git/refs" / LOCK_NAME, clone / ".git" / LOCK_NAME):
        if not path.exists():
            continue
        with path.open("r") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
    return True


@pytest.mark.parametrize("name", ["omnimarket", "unlisted_registry_clone"])
def test_reconcile_restores_cut_history_and_names_the_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / name
    if not clone.exists():
        extra_clone(tmp_path, clone)
    trees = linked_worktrees(tmp_path, clone)
    boundary = cut(clone)
    assert [merge_base(tree) for tree in trees] == [1, 1]
    before = snapshot(clone, trees)

    result = run(root)

    assert not (clone / ".git/shallow").exists()
    assert [merge_base(tree) for tree in trees] == [0, 0]
    assert history_lines(result) == [
        f"history cut short: clone={name} cut_at={CUT_AT_TEXT} "
        f"boundary={boundary}; restored to full history"
    ]
    assert result.exit_code == 0
    assert snapshot(clone, trees) == before
    assert lock_is_free(clone)

    log = git_log(tmp_path, monkeypatch)
    again = run(root)
    assert history_lines(again) == []
    assert history_fetches(log) == []


def test_reconcile_restores_cut_history_only_where_there_is_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    log = git_log(tmp_path, monkeypatch)
    result = run(root)
    assert result.exit_code == 0
    assert history_lines(result) == []
    assert history_fetches(log) == []


@pytest.mark.parametrize("remote", ["absent", "silent"])
def test_reconcile_restores_cut_history_or_refuses_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: str
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "unlisted_registry_clone"
    extra_clone(tmp_path, clone)
    boundary = cut(clone)
    if remote == "absent":
        run_git(clone, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    else:
        silent = tmp_path / "silent.sh"
        silent.write_text("#!/bin/sh\nsleep 60\n")
        silent.chmod(0o755)
        run_git(clone, "config", "remote.origin.uploadpack", str(silent))
    marker = (clone / ".git/shallow").read_text()

    result = run(root, step_timeout_s=5)

    assert result.exit_code == (2 if remote == "absent" else 5)
    lines = history_lines(result)
    assert len(lines) == 1
    assert lines[0].startswith(
        f"REFUSED history cut short: clone=unlisted_registry_clone "
        f"cut_at={CUT_AT_TEXT} boundary={boundary}; not restored: "
    )
    assert (clone / ".git/shallow").read_text() == marker
    assert lock_is_free(clone)
    assert not (root / ".onex-reconcile-host.lock").exists()


def test_reconcile_restores_cut_history_refuses_when_the_fetch_leaves_it_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fetch that answers success is not believed while the marker is still there."""
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    boundary = cut(clone)
    real = shutil.which("git")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "git"
    shim.write_text(
        f'#!/bin/sh\ncase "$*" in *--unshallow*) exit 0;; esac\nexec "{real}" "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    result = run(root)

    assert result.exit_code == 2
    assert history_lines(result) == [
        f"REFUSED history cut short: clone=omnimarket cut_at={CUT_AT_TEXT} "
        f"boundary={boundary}; not restored: fetch exited 0: the history is still cut"
    ]


def test_reconcile_restores_cut_history_of_a_boundary_no_branch_reaches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    seed = tmp_path / "seed"
    run_git(seed, "checkout", "--quiet", "-b", "short-lived")
    (seed / "tracked").write_text("side\n")
    run_git(seed, "commit", "-am", "side")
    run_git(seed, "push", "--quiet", "origin", "short-lived")
    run_git(clone, "fetch", "--quiet", "--depth=1", "origin", "short-lived")
    run_git(clone, "update-ref", "-d", "refs/remotes/origin/short-lived")
    run_git(seed, "push", "--quiet", "origin", ":short-lived")
    assert (clone / ".git/shallow").exists()

    result = run(root)

    assert result.exit_code == 0
    assert not (clone / ".git/shallow").exists()


def test_reconcile_restores_cut_history_in_check_mode_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    boundary = cut(clone)
    log = git_log(tmp_path, monkeypatch)
    result = run(root, "check")
    assert result.exit_code == 2
    assert history_lines(result) == [
        f"history cut short: clone=omnimarket cut_at={CUT_AT_TEXT} "
        f"boundary={boundary}; check mode changes nothing"
    ]
    assert (clone / ".git/shallow").read_text().strip() == boundary
    assert history_fetches(log) == []
    assert not (clone / ".git/refs" / LOCK_NAME).exists()


@pytest.mark.parametrize("lock_path", [f"refs/{LOCK_NAME}", LOCK_NAME])
def test_reconcile_restores_cut_history_waits_for_the_clone_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock_path: str
) -> None:
    """A refresh that holds the lock and repairs first leaves the run nothing to do."""
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    cut(clone)
    log = git_log(tmp_path, monkeypatch)
    results: list[ModelHostReconcileRunResult] = []
    with (clone / ".git" / lock_path).open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        thread = threading.Thread(target=lambda: results.append(run(root)))
        thread.start()
        time.sleep(4)
        assert thread.is_alive()
        assert (clone / ".git/shallow").exists()
        assert history_fetches(log) == []
        run_git(clone, "fetch", "--quiet", "--unshallow", "origin")
    thread.join(timeout=60)
    assert results[0].exit_code == 0
    assert history_lines(results[0]) == []
    assert history_fetches(log) == []


def test_reconcile_restores_cut_history_once_for_two_runs_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    cut(clone)
    log = git_log(tmp_path, monkeypatch)
    results: list[ModelHostReconcileRunResult] = []
    threads = [
        threading.Thread(target=lambda: results.append(run(root))) for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    # The second run either finds the host lock held (4) or finds a whole clone (0).
    assert sorted(result.exit_code for result in results) in ([0, 0], [0, 4])
    assert sum(len(history_lines(result)) for result in results) == 1
    assert len(history_fetches(log)) == 1
    assert not (clone / ".git/shallow").exists()


def test_reconcile_restores_cut_history_never_outside_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    outside = [
        extra_clone(tmp_path, tmp_path / "outside"),
        extra_clone(tmp_path, root / "omni_worktrees/nested/clone"),
    ]
    markers = [cut(clone) for clone in outside]
    (root / "linked_outside").symlink_to(outside[0])
    result = run(root)
    assert result.exit_code == 0
    assert history_lines(result) == []
    assert [(c / ".git/shallow").read_text().strip() for c in outside] == markers
