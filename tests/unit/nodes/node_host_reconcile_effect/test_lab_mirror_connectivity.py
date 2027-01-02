# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the hourly mirror pass with real Git objects under a temporary home."""

import fcntl
import subprocess
from pathlib import Path
from typing import IO, Any

import pytest

from omnimarket.handlers.flock_wait import wait_for_flock
from omnimarket.nodes.node_host_reconcile_effect.handlers import (
    handler_host_reconcile_effect,
)
from omnimarket.nodes.node_host_reconcile_effect.handlers.adapter_holder import (
    ReconcileStopError,
)
from omnimarket.nodes.node_host_reconcile_effect.handlers.handler_host_reconcile_effect import (
    _ReconcilePass,
)
from tests.test_host_reconcile_cut_history import one_pass, run
from tests.test_host_reconcile_effect import run_git, setup_workspace

pytestmark = pytest.mark.unit


def mirror(tmp_path: Path, name: str) -> Path:
    repos = tmp_path / "home/lab-run/repos"
    repos.mkdir(parents=True, exist_ok=True)
    path = repos / f"{name}.git"
    run_git(
        repos,
        "clone",
        "--mirror",
        "--no-hardlinks",
        str(tmp_path / "remote.git"),
        str(path),
    )
    return path


def lose_object(path: Path, revision: str) -> str:
    oid = run_git(path, "rev-parse", revision)
    (path / "objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(subprocess.CalledProcessError) as broken:
        run_git(path, "fsck", "--connectivity-only")
    assert oid in broken.value.stdout + broken.value.stderr
    return oid


def test_hourly_run_repairs_each_mirror_under_its_ensure_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    seed = tmp_path / "seed"
    (seed / "tracked").write_text("only on the side branch")
    run_git(seed, "commit", "-am", "side")
    run_git(seed, "push", "origin", "HEAD:refs/heads/side")
    # Neither tip reaches the other, so branches and tags must both be fetched.
    run_git(seed, "switch", "-c", "release-only", "HEAD~1")
    run_git(seed, "commit", "--allow-empty", "-m", "tag only")
    run_git(seed, "push", "origin", "HEAD:refs/tags/release")
    first = mirror(tmp_path, "first")
    second = mirror(tmp_path, "with.dots")
    tagged = mirror(tmp_path, "tagged")
    healthy = mirror(tmp_path, "whole")
    lost = {
        first: lose_object(first, "dev^{tree}"),
        second: lose_object(second, "side:tracked"),
        tagged: lose_object(tagged, "refs/tags/release"),
    }
    # A refresh may race a writer. The repair owns objects, never the writer's refs.
    run_git(first, "branch", "local", "side")
    run_git(first, "config", "fetch.prune", "true")
    run_git(first, "config", "fetch.pruneTags", "true")
    run_git(first, "tag", "local-only", "side")
    run_git(seed, "push", "origin", "HEAD~1:refs/heads/another")
    before = run_git(first, "show-ref", "--head")
    calls: dict[Path, list[str]] = {path: [] for path in (*lost, healthy)}
    original = _ReconcilePass.command

    def observe(
        self: _ReconcilePass, args: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        for path, seen in calls.items():
            if str(path) in args and ("fsck" in args or "fetch" in args):
                with (
                    path.with_suffix(".ensure.lock").open() as lock,
                    pytest.raises(BlockingIOError),
                ):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if "fetch" in args:
                    assert "--refetch" in args
                    assert not any(
                        arg.startswith(
                            ("--depth", "--deepen", "--shallow", "--unshallow")
                        )
                        for arg in args
                    )
                    seen.append("fetch")
                else:
                    assert "--connectivity-only" in args
                    seen.append("fsck")
        return original(self, args, **kwargs)

    monkeypatch.setattr(_ReconcilePass, "command", observe)
    result = run(root)

    assert result.exit_code == 0, result.diagnostics
    for path, oid in lost.items():
        assert calls[path] == ["fsck", "fetch", "fsck"]
        run_git(path, "cat-file", "-e", oid)
        run_git(path, "fsck", "--connectivity-only")
        assert not (path / "FETCH_HEAD").exists()
        assert run_git(path, "rev-parse", "--is-shallow-repository") == "false"
    assert run_git(first, "show-ref", "--head") == before
    assert calls[healthy] == ["fsck"]
    assert {
        s.surface: s.verdict for s in result.surfaces if s.surface.startswith("mirror:")
    } == {
        "mirror:first": "MOVED",
        "mirror:with.dots": "MOVED",
        "mirror:tagged": "MOVED",
        "mirror:whole": "ALREADY_AT_TARGET",
    }
    again = run(root)
    assert again.exit_code == 0
    assert [s.verdict for s in again.surfaces if s.surface.startswith("mirror:")] == [
        "ALREADY_AT_TARGET"
    ] * 4
    assert calls[first] == ["fsck", "fetch", "fsck", "fsck"]


def test_check_reports_missing_object_without_fetching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    path = mirror(tmp_path, "check")
    path.with_suffix(".ensure.lock").touch()
    oid = lose_object(path, "dev:tracked")
    result = run(root, "check")
    assert result.exit_code == 2
    assert [
        (s.surface, s.verdict)
        for s in result.surfaces
        if s.surface.startswith("mirror:")
    ] == [("mirror:check", "UNHEALTHY")]
    assert not (path / "objects" / oid[:2] / oid[2:]).exists()
    with pytest.raises(subprocess.CalledProcessError):
        run_git(path, "cat-file", "-e", oid)


@pytest.mark.parametrize("failure", ["offline", "local-only"])
def test_unrepaired_mirror_fails_by_name_and_the_next_mirror_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    broken = mirror(tmp_path, "broken")
    other = mirror(tmp_path, "other")
    if failure == "offline":
        run_git(broken, "remote", "set-url", "origin", str(tmp_path / "absent.git"))
    else:
        # The fetch can succeed but cannot supply a tree reachable only locally.
        seed = tmp_path / "seed"
        (seed / "tracked").write_text("private to the cache")
        run_git(seed, "commit", "-am", "local")
        run_git(seed, "push", str(broken), "HEAD:refs/heads/local")
    lose_object(broken, "dev^{tree}" if failure == "offline" else "local^{tree}")
    before = run_git(broken, "show-ref")
    oid = lose_object(other, "dev:tracked")
    result = run(root)
    assert result.exit_code == 2
    failed = [s for s in result.surfaces if s.remedy]
    assert [(s.surface, s.verdict) for s in failed] == [("mirror:broken", "UNHEALTHY")]
    assert "fsck" in failed[0].detail
    expected = "refetch exited 0" if failure == "local-only" else "no origin"
    assert expected in failed[0].detail
    assert run_git(broken, "show-ref") == before
    with pytest.raises(subprocess.CalledProcessError):
        run_git(broken, "fsck", "--connectivity-only")
    run_git(other, "cat-file", "-e", oid)
    with broken.with_suffix(".ensure.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_busy_ensure_lock_refuses_even_a_healthy_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    path = mirror(tmp_path, "busy")

    def bounded_wait(handle: IO[str], lock: Path, wait_s: float) -> None:
        assert 0 < wait_s <= 1
        wait_for_flock(handle, lock, wait_s)

    monkeypatch.setattr(handler_host_reconcile_effect, "wait_for_flock", bounded_wait)
    with path.with_suffix(".ensure.lock").open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        result = run(root, step_timeout_s=1)
    assert result.exit_code == 2
    assert [(s.surface, s.verdict) for s in result.surfaces if s.remedy] == [
        ("mirror:busy", "INDETERMINATE")
    ]
    assert any(
        "busy.ensure.lock" in line and "TimeoutError" in line
        for line in result.diagnostics
    )


def test_only_bare_mirrors_directly_under_the_mirror_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    reconcile = one_pass(root)
    reconcile.reconcile_lab_mirrors()
    repos = tmp_path / "home/lab-run/repos"
    assert not repos.exists()
    repos.mkdir(parents=True)
    reconcile.reconcile_lab_mirrors()
    assert not reconcile.facts
    run_git(repos, "init", "--bare", "empty.git")
    run_git(repos, "init", "checkout.git")
    run_git(repos, "init", "--bare", "not-bare.git")
    run_git(repos / "not-bare.git", "config", "core.bare", "false")
    (repos / "not-bare.ensure.lock").touch()
    run_git(repos, "init", "--bare", "nested/ignored.git")
    (repos / "link.git").symlink_to(tmp_path / "remote.git")
    (repos / "file.git").touch()
    (repos / "other.git").mkdir()
    reconcile.reconcile_lab_mirrors()
    assert [fact.surface for fact in reconcile.facts] == ["mirror:empty"]
    assert set(repos.glob("*.ensure.lock")) == {
        repos / "empty.ensure.lock",
        repos / "not-bare.ensure.lock",
    }


def test_missing_lock_in_check_mode_and_linked_lock_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    path = mirror(tmp_path, "locked")
    lock = path.with_suffix(".ensure.lock")
    result = run(root, "check")
    assert not lock.exists()
    assert any("locked.ensure.lock" in line for line in result.diagnostics)
    assert [(s.surface, s.verdict) for s in result.surfaces if s.remedy] == [
        ("mirror:locked", "INDETERMINATE")
    ]
    target = tmp_path / "target"
    target.write_text("untouched")
    lock.symlink_to(target)
    reconcile = one_pass(root)
    reconcile.reconcile_lab_mirrors()
    assert [(f.surface, f.kind) for f in reconcile.facts] == [
        ("mirror:locked", "indeterminate")
    ]
    assert target.read_text() == "untouched"


def test_unreadable_bare_probe_is_indeterminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    path = mirror(tmp_path, "unreadable")
    (path / "config").write_text("[broken")
    reconcile = one_pass(root)
    reconcile.reconcile_lab_mirrors()
    assert [(f.surface, f.kind) for f in reconcile.facts] == [
        ("mirror:unreadable", "indeterminate")
    ]


def test_many_remote_refs_use_stdin_and_failed_fetch_is_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    path = mirror(tmp_path, "many")
    lose_object(path, "dev:tracked")
    reconcile = one_pass(root)
    original = reconcile.command
    refs = [f"refs/heads/branch-{number}" for number in range(100_000)]
    tip = run_git(path, "rev-parse", "dev")
    seen: list[str] = []

    def remote(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "ls-remote" in args:
            return subprocess.CompletedProcess(
                args, 0, "".join(f"{tip}\t{ref}\n" for ref in refs), ""
            )
        if "fetch" in args:
            assert "--stdin" in args
            assert kwargs["input_text"].splitlines() == refs
            assert not set(refs).intersection(args)
            seen.append("fetch")
            return subprocess.CompletedProcess(args, 128, "", "transport failure")
        if "fsck" in args:
            seen.append("fsck")
        return original(args, **kwargs)

    monkeypatch.setattr(reconcile, "command", remote)
    reconcile.reconcile_lab_mirrors()
    assert seen == ["fsck", "fetch", "fsck"]
    assert [(f.surface, f.kind) for f in reconcile.facts] == [
        ("mirror:many", "unhealthy")
    ]


def test_expired_run_releases_the_lock_and_names_the_unchecked_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    path = mirror(tmp_path, "late")
    reconcile = one_pass(root)
    reconcile.deadline = 0
    with pytest.raises(ReconcileStopError, match="TIMEOUT") as stopped:
        reconcile.reconcile_lab_mirrors()
    assert stopped.value.code == 5
    assert [(f.surface, f.kind) for f in reconcile.facts] == [
        ("mirror:late", "indeterminate")
    ]
    with path.with_suffix(".ensure.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
