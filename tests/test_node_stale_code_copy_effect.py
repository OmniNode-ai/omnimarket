# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly check names each stale code copy and refuses an unpack into a clone (OMN-19912)."""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_stale_code_copy_effect.handlers.handler_stale_code_copy import (
    HandlerStaleCodeCopy,
)
from omnimarket.nodes.node_stale_code_copy_effect.handlers.schedule import (
    render_systemd,
)
from omnimarket.nodes.node_stale_code_copy_effect.models.model_stale_code_copy import (
    ModelCopyLimits,
    ModelStaleCodeCopyRequest,
    ModelStaleCodeCopyResult,
)
from omnimarket.nodes.node_stale_code_copy_effect.runtime_stale_code_copy import (
    load_schedule,
    main,
)

pytestmark = pytest.mark.unit

LIMITS = ModelCopyLimits(
    stale_after_seconds=3600,
    lock_settle_seconds=60,
    git_timeout_seconds=30,
    max_scanned_entries=200_000,
)


def git(cwd: Path, *args: str, when: int | None = None) -> str:
    # Scrubbed: an inherited GIT_DIR would point this at the real repository.
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    if when is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"{when} +0000"
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        env=scrub_git_location_env(env),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_copy(path: Path, ages_s: list[int]) -> Path:
    """A copy whose origin/main holds one commit per age that its own main has not taken."""
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    now = int(time.time())
    git(path, "commit", "-q", "--allow-empty", "-m", "base", when=now - 999_999)
    base = git(path, "rev-parse", "HEAD")
    for age in ages_s:
        git(path, "commit", "-q", "--allow-empty", "-m", "ahead", when=now - age)
    git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(path, "reset", "-q", "--soft", base)
    return path


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if ".git" in path.parts and path.is_file():
            digest.update(f"{path}:{path.stat().st_mtime_ns}".encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


@pytest.fixture
def registry(tmp_path: Path) -> Path:
    root = tmp_path / "registry"
    root.mkdir()
    return root


def check(registry: Path, *extra: Path) -> ModelStaleCodeCopyResult:
    return HandlerStaleCodeCopy().handle(
        ModelStaleCodeCopyRequest(
            registry_root=str(registry),
            extra_roots=tuple(map(str, extra)),
            limits=LIMITS,
        )
    )


def guard(registry: Path, destination: Path, *extra: Path) -> ModelStaleCodeCopyResult:
    return HandlerStaleCodeCopy().handle(
        ModelStaleCodeCopyRequest(
            operation="guard_unpack",
            limits=LIMITS,
            registry_root=str(registry),
            extra_roots=tuple(map(str, extra)),
            destination=str(destination),
        )
    )


def lines_for(result: ModelStaleCodeCopyResult, path: Path) -> list[str]:
    return [line for line in result.lines if f"path={path} " in f"{line} "]


def test_stale_copy_behind_over_an_hour_gets_one_line(registry: Path) -> None:
    stale = make_copy(registry / "registry_clone", [3 * 3600, 60])
    extra = make_copy(registry.parent / "extra", [])
    nested = make_copy(extra / "nested_copy", [2 * 3600])
    make_copy(registry / "fresh_clone", [600])
    make_copy(registry / "current_clone", [])
    make_copy(registry / "worktrees" / "not_a_clone", [9 * 3600])

    result = check(registry, extra)

    [line] = lines_for(result, stale)
    assert "behind=2 " in line
    assert "branch=origin/main " in line
    assert "oldest_age=3h00m" in line
    [nested_line] = lines_for(result, nested)
    assert "behind=1 " in nested_line
    assert len(result.lines) == 2
    assert {Path(copy.path).name: copy.behind for copy in result.copies} == {
        "registry_clone": 2,
        "fresh_clone": 1,
        "current_clone": 0,
        "extra": 0,
        "nested_copy": 1,
    }


def test_stale_copy_ownerless_ref_lock_is_named_by_path_and_age(
    registry: Path,
) -> None:
    clone = make_copy(registry / "clone", [])
    lock = clone / ".git" / "refs" / "heads" / "dev.lock"
    lock.write_text("")
    os.utime(lock, (time.time() - 7200, time.time() - 7200))

    [line] = check(registry).lines

    assert f"lock={lock} " in line
    assert "age=2h00m" in line
    assert lock.exists()


def test_stale_copy_held_ref_lock_is_not_called_ownerless(registry: Path) -> None:
    clone = make_copy(registry / "clone", [])
    lock = clone / ".git" / "HEAD.lock"
    with lock.open("w"):
        os.utime(lock, (time.time() - 7200, time.time() - 7200))
        assert check(registry).lines == ()


def test_stale_copy_sync_flock_file_is_not_a_ref_lock(registry: Path) -> None:
    """A file directly under refs/ locks no ref, except refs/stash."""
    clone = make_copy(registry / "clone", [])
    old = time.time() - 7200
    for name in ("onex-canonical-clone-sync.lock", "stash.lock"):
        lock = clone / ".git" / "refs" / name
        lock.write_text("")
        os.utime(lock, (old, old))

    [line] = check(registry).lines

    assert "refs/stash.lock " in line


def test_stale_copy_unreadable_origin_is_named_not_counted_current(
    registry: Path,
) -> None:
    clone = make_copy(registry / "clone", [])
    git(clone, "update-ref", "-d", "refs/remotes/origin/main")

    [line] = check(registry).lines

    assert f"path={clone} " in line
    assert "unreadable" in line


def test_stale_copy_check_writes_nothing_in_a_copy(registry: Path) -> None:
    clone = make_copy(registry / "clone", [2 * 3600])
    before = tree_digest(clone)

    check(registry)

    assert tree_digest(clone) == before


@pytest.fixture
def guarded(registry: Path) -> tuple[Path, Path]:
    """A registry root that is itself a clone, ignoring its scratch tree, and one clone."""
    make_copy(registry, [])
    (registry / ".gitignore").write_text("scratch/\n")
    (registry / "scratch").mkdir()
    clone = make_copy(registry / "clone", [])
    (clone / "src").mkdir()
    (clone / "src" / "tracked.py").write_text("tracked\n")
    return registry, clone


def test_unpack_refuses_a_scratch_folder_holding_a_link_into_a_clone(
    guarded: tuple[Path, Path],
) -> None:
    """The shape of 2026-12-18: tar over a scratch folder followed a link into a clone."""
    registry, clone = guarded
    scratch = registry / "scratch" / "unpack"
    (scratch / "deep").mkdir(parents=True)
    (scratch / "deep" / "src").symlink_to(clone / "src")

    result = guard(registry, scratch)

    assert result.refused
    assert str(scratch / "deep" / "src") in result.reason
    assert str(clone) in result.reason


def test_unpack_refuses_a_link_reached_through_another_link(
    guarded: tuple[Path, Path], tmp_path: Path
) -> None:
    registry, clone = guarded
    middle = tmp_path / "middle"
    middle.mkdir()
    (middle / "again").symlink_to(clone / "src" / "tracked.py")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "hop").symlink_to(middle)

    assert guard(registry, scratch).refused


@pytest.mark.parametrize(
    "relative", ["clone", "clone/src", "clone/new/dir", ".", "newdir"]
)
def test_unpack_refuses_a_destination_inside_a_clone(
    guarded: tuple[Path, Path], relative: str
) -> None:
    registry, _ = guarded

    assert guard(registry, registry / relative).refused


def test_unpack_refuses_a_destination_that_links_or_contains_a_clone(
    guarded: tuple[Path, Path], tmp_path: Path
) -> None:
    registry, clone = guarded
    link = tmp_path / "link"
    link.symlink_to(clone)

    assert guard(registry, link).refused
    assert guard(registry, link / "below").refused
    assert guard(registry, registry.parent).refused


def test_unpack_allows_a_plain_scratch_folder(
    guarded: tuple[Path, Path], tmp_path: Path
) -> None:
    registry, clone = guarded
    worktree = registry / "scratch" / "tree"
    git(clone, "worktree", "add", "-q", "--detach", str(worktree))
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "self").symlink_to(plain)

    for destination in (plain, registry / "scratch" / "new", worktree):
        result = guard(registry, destination)
        assert not result.refused, result.reason


def test_unpack_refuses_when_the_registry_root_cannot_be_read(tmp_path: Path) -> None:
    assert guard(tmp_path / "absent", tmp_path / "dest").refused


def test_cli_prints_the_lines_and_refuses_the_unpack(
    guarded: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    registry, clone = guarded
    root = ["--registry-root", str(registry)]
    git(clone, "update-ref", "-d", "refs/remotes/origin/main")

    assert main(["check", *root]) == 0
    assert f"unreadable path={clone} " in capsys.readouterr().out
    assert main(["guard-unpack", str(clone / "src"), *root]) == 1
    assert "REFUSED unpack" in capsys.readouterr().err
    assert main(["guard-unpack", str(registry / "scratch" / "new"), *root]) == 0
    assert main(["check"]) == 2
    assert main(["check", *root, "--extra-root", str(registry / "absent")]) == 2


def test_unpack_refuses_a_clone_beside_the_registry_root(
    guarded: tuple[Path, Path],
) -> None:
    registry, _ = guarded
    beside = make_copy(registry.parent / "beside", [])

    assert guard(registry, beside / "src").refused


def test_the_hourly_timer_runs_the_check_verb(tmp_path: Path) -> None:
    schedule = load_schedule()

    service, timer = render_systemd(
        schedule,
        registry_root=tmp_path,
        python=tmp_path / "venv" / "bin" / "python",
        extra_roots=[tmp_path / "extra"],
    )

    assert (
        "-m omnimarket.nodes.node_stale_code_copy_effect check "
        f"--registry-root {tmp_path} --extra-root {tmp_path / 'extra'}\n"
    ) in service
    assert f"OnCalendar={schedule.cadence.on_calendar}\n" in timer
    assert schedule.cadence.on_calendar.startswith("*-*-* *:")
