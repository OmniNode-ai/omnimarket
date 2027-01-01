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
from omnimarket.nodes.node_host_reconcile_effect.handlers.handler_host_reconcile_effect import (
    _ReconcilePass,
)
from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    publish_topics,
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
    # The run's own fetch: it turns Git's automatic maintenance off.
    return [line for line in calls if "gc.auto=0" in line and "--unshallow" in line]


# What a repair may change: the cut mark, the objects (history and Git's own
# maintenance files) and the two lock files of the clone sync.
REPAIR_MAY_CHANGE = (
    ".git/shallow",
    ".git/objects/",
    f".git/refs/{LOCK_NAME}",
    f".git/{LOCK_NAME}",
)


def every_file(clone: Path, trees: list[Path]) -> dict[str, bytes]:
    """Each file of the clone and its worktrees that a repair must not touch."""
    found: dict[str, bytes] = {}
    for top in (clone, *trees):
        for path in sorted(top.rglob("*")):
            name = path.relative_to(top).as_posix()
            if path.is_file() and not name.startswith(REPAIR_MAY_CHANGE):
                found[f"{top.name}/{name}"] = path.read_bytes()
    return found


def refs_and_heads(clone: Path, trees: list[Path]) -> dict[str, str]:
    return {
        "branches": run_git(clone, "for-each-ref", "refs/heads"),
        "remote branches": run_git(clone, "for-each-ref", "refs/remotes"),
        "tags": run_git(clone, "for-each-ref", "refs/tags"),
        "HEAD": " ".join(run_git(p, "rev-parse", "HEAD") for p in (clone, *trees)),
        "index": " ".join(run_git(p, "ls-files", "--stage") for p in (clone, *trees)),
        "worktree list": run_git(clone, "worktree", "list", "--porcelain"),
    }


def advance_remote(tmp_path: Path, branch: str = "dev") -> str:
    seed = tmp_path / "seed"
    (seed / "tracked").write_text("later\n")
    run_git(seed, "commit", "-am", "later")
    run_git(seed, "push", "--quiet", "origin", branch)
    return run_git(seed, "rev-parse", "HEAD")


def run(
    root: Path, mode: str = "repair", **updates: object
) -> ModelHostReconcileRunResult:
    return handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, mode, **updates)
    )


def one_pass(root: Path) -> _ReconcilePass:
    return _ReconcilePass(
        command(root),
        RecordingEvaluator(),
        RecordingPublisher(),
        publish_topics()[0],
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


@pytest.mark.parametrize("name", ["omnimarket", "omnibase_infra"])
def test_reconcile_restores_cut_history_and_names_the_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / name
    if name == "omnibase_infra":
        # Its scripts are untracked files of the fixture; they must survive too.
        assert (clone / "scripts/reconcile_verify_movement.py").is_file()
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
    clone = root / "omnimarket"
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
        f"REFUSED history cut short: clone=omnimarket "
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


def test_reconcile_restores_cut_history_of_listed_clones_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder the host's clone list does not name may be cut on purpose."""
    root = workspace(tmp_path, monkeypatch)
    scratch = extra_clone(tmp_path, root / "job_scratch_copy")
    boundary = cut(scratch)
    before = every_file(scratch, [])
    log = git_log(tmp_path, monkeypatch)

    result = run(root)

    assert result.exit_code == 0
    assert history_lines(result) == [
        f"history cut short: clone=job_scratch_copy cut_at={CUT_AT_TEXT} "
        f"boundary={boundary}; not in the host's clone list, left alone"
    ]
    assert (scratch / ".git/shallow").read_text().strip() == boundary
    assert every_file(scratch, []) == before
    assert not (scratch / ".git/refs" / LOCK_NAME).exists()
    assert history_fetches(log) == []


def test_reconcile_restores_cut_history_and_changes_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone whose own settings would move refs on an ordinary fetch."""
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    trees = linked_worktrees(tmp_path, clone)
    run_git(clone, "branch", "mirror", "origin/dev~1")
    run_git(
        clone,
        "config",
        "--add",
        "remote.origin.fetch",
        "+refs/heads/dev:refs/heads/mirror",
    )
    run_git(clone, "update-ref", "refs/remotes/origin/gone", "origin/dev")
    for key, value in (
        ("fetch.prune", "true"),
        ("fetch.pruneTags", "true"),
        ("fetch.recurseSubmodules", "true"),
        ("fetch.writeCommitGraph", "true"),
        ("remote.origin.tagOpt", "--tags"),
    ):
        run_git(clone, "config", key, value)
    run_git(clone, "tag", "local-only", "origin/dev")
    cut(clone)
    advance_remote(tmp_path)
    run_git(tmp_path / "seed", "tag", "upstream-tag")
    run_git(tmp_path / "seed", "push", "--quiet", "origin", "upstream-tag")
    # The repair alone: the run's ordinary refresh is a different step.
    monkeypatch.setattr(_ReconcilePass, "plan_owner", lambda *_: None)
    reconcile = one_pass(root)
    before = refs_and_heads(clone, trees)
    files = every_file(clone, trees)

    reconcile.restore_cut_history(["omnimarket"])

    assert not (clone / ".git/shallow").exists()
    assert refs_and_heads(clone, trees) == before
    assert every_file(clone, trees) == files
    assert [merge_base(tree) for tree in trees] == [0, 0]


SECOND_PROCESS = {
    "branch": 'git -C "{clone}" branch made-meanwhile HEAD',
    "commit": (
        'git -C "{tree}" -c user.name=Other -c user.email=other '
        "commit --quiet --allow-empty -m meanwhile"
    ),
    "refresh": "{fetch} origin",
    "whole refresh": '{fetch} --unshallow origin || [ ! -e "{clone}/.git/shallow" ]',
    "cutting refresh": "{fetch} --depth=1 origin dev",
}


def plant(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    clone: Path,
    moment: str,
    action: str,
) -> Path:
    """Run ``action`` as another process before, during or after the repair's fetch."""
    real = shutil.which("git")
    ran = tmp_path / "second.ran"
    script = tmp_path / "second.sh"
    # Claimed before the action: a fetch of the action that comes back to this
    # script records that and stops, so it can never start processes without end.
    script.write_text(
        f'#!/bin/sh\n[ -e "{ran}" ] && exit 0\n'
        f'mkdir "{tmp_path}/second.claim" 2>/dev/null || '
        f'{{ : >"{tmp_path}/second.again"; exit 0; }}\n'
        f'PATH="{Path(str(real)).parent}:$PATH"\n'
        "unset GIT_DIR GIT_PROTOCOL\n"
        f'{action} >"{tmp_path}/second.log" 2>&1\necho $? >"{ran}"\n'
    )
    script.chmod(0o755)
    if moment == "middle":
        # The fetch has read the cut mark and is being served.
        pack = tmp_path / "upload-pack.sh"
        pack.write_text(f'#!/bin/sh\n"{script}"\nexec git-upload-pack "$@"\n')
        pack.chmod(0o755)
        run_git(clone, "config", "remote.origin.uploadpack", str(pack))
        return ran
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "git"
    before = f'"{script}"; exec "{real}" "$@"'
    after = f'"{real}" "$@"; rc=$?; "{script}"; exit $rc'
    body = before if moment == "start" else after
    shim.write_text(
        f'#!/bin/sh\ncase "$*" in *--unshallow*) {body};; esac\nexec "{real}" "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return ran


@pytest.mark.parametrize("moment", ["start", "middle", "end"])
@pytest.mark.parametrize("other", list(SECOND_PROCESS))
def test_reconcile_restores_cut_history_while_another_process_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moment: str, other: str
) -> None:
    """A plain git process takes no lock of ours: its work survives, the answer is true."""
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    trees = linked_worktrees(tmp_path, clone)
    boundary = cut(clone)
    later = advance_remote(tmp_path)
    ran = plant(
        tmp_path,
        monkeypatch,
        clone,
        moment,
        SECOND_PROCESS[other].format(
            clone=clone,
            tree=trees[0],
            # Its own upload-pack, so the planted one is not run from inside itself.
            # The option, not ``-c remote.origin.uploadpack``: Git keeps the first
            # configured value, which is the planted one.
            fetch=f'git -C "{clone}" fetch --quiet --upload-pack=git-upload-pack',
        ),
    )
    monkeypatch.setattr(_ReconcilePass, "plan_owner", lambda *_: None)
    reconcile = one_pass(root)
    kept = run_git(clone, "rev-parse", "one")

    reconcile.restore_cut_history(["omnimarket"])

    assert ran.read_text().strip() == "0", (tmp_path / "second.log").read_text()
    assert not (tmp_path / "second.again").exists(), (
        "the second process's own fetch came back to the planted script"
    )
    if other == "branch":
        assert run_git(clone, "rev-parse", "made-meanwhile")
    elif other == "commit":
        assert run_git(clone, "rev-parse", "one~1") == kept
    elif other == "refresh":
        assert run_git(clone, "rev-parse", "origin/dev") == later
    elif other == "whole refresh" and moment != "end":
        # At the end Git itself refuses to complete an already whole clone.
        assert run_git(clone, "rev-parse", "origin/dev") == later
    lines = [s for s in reconcile.diagnostics if "history cut short: " in s]
    assert len(lines) == 1
    assert f"boundary={boundary}" in lines[0]
    if (clone / ".git/shallow").exists():
        assert lines[0].startswith("REFUSED ")
        assert "not restored: " in lines[0]
    else:
        assert not lines[0].startswith("REFUSED ")
        assert run_git(clone, "rev-list", "--count", "--all")
    assert lock_is_free(clone)


@pytest.mark.parametrize("exit_code", [0, 128])
def test_reconcile_restores_cut_history_never_reports_a_half_repair_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    """The mark is gone and the history it stood for never arrived."""
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    cut_clone = tmp_path / "half"
    run_git(
        tmp_path,
        "clone",
        "--quiet",
        "--depth=1",
        f"file://{tmp_path / 'remote.git'}",
        str(cut_clone),
    )
    shutil.rmtree(clone / ".git")
    shutil.move(cut_clone / ".git", clone / ".git")
    real = shutil.which("git")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "git"
    shim.write_text(
        f'#!/bin/sh\ncase "$*" in *--unshallow*) rm "{clone}/.git/shallow"; '
        f'exit {exit_code};; esac\nexec "{real}" "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(_ReconcilePass, "plan_owner", lambda *_: None)
    reconcile = one_pass(root)

    reconcile.restore_cut_history(["omnimarket"])

    lines = [s for s in reconcile.diagnostics if "history cut short: " in s]
    assert len(lines) == 1
    assert lines[0].startswith("REFUSED history cut short: clone=omnimarket ")
    assert "a commit of the history is missing" in lines[0] or exit_code != 0


def test_reconcile_restores_cut_history_refresh_takes_the_same_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    later = advance_remote(tmp_path)
    old = run_git(clone, "rev-parse", "origin/dev")
    results: list[ModelHostReconcileRunResult] = []
    with (clone / ".git/refs" / LOCK_NAME).open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        thread = threading.Thread(target=lambda: results.append(run(root)))
        thread.start()
        time.sleep(4)
        assert thread.is_alive()
        assert run_git(clone, "rev-parse", "origin/dev") == old
    thread.join(timeout=60)
    assert run_git(clone, "rev-parse", "origin/dev") == later


def test_reconcile_restores_cut_history_reports_a_refresh_that_never_got_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    with (clone / ".git/refs" / LOCK_NAME).open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        result = run(root, step_timeout_s=2)
    assert result.exit_code == 2
    assert [s.surface for s in result.surfaces if s.surface.startswith("refresh:")] == [
        "refresh:omnimarket"
    ]
