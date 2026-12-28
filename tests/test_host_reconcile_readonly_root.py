# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check run on a read-only registry root returns the host's verdict, not exit 3.

Lanes run in a sandbox whose registry root is read-only, so creating
`.onex-reconcile-host.lock` there fails with Errno 30. Check mode mutates
nothing, so a root it cannot write to is not a reason to stop; repair mode
keeps the lock it always took and still stops.

The same holds for a clone whose ``.git`` cannot be written (OMN-18984): a check
names it and finds no fault in that; a repair still reports it as one.
"""

import errno
import fcntl
import os
import socket
import stat
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import pytest

from omnimarket.nodes.node_host_reconcile_effect.__main__ import main
from omnimarket.nodes.node_host_reconcile_effect.handlers import (
    handler_host_reconcile_effect as handler_module,
)
from tests.test_host_reconcile_cut_history import (
    CUT_AT_TEXT,
    cut,
    history_lines,
    workspace,
)
from tests.test_host_reconcile_cut_history import (
    LOCK_NAME as SYNC_LOCK_NAME,
)
from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    run_git,
    setup_workspace,
)

pytestmark = pytest.mark.unit

LOCK_NAME = ".onex-reconcile-host.lock"


@pytest.fixture
def read_only_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make creating the lock directory fail the way the lane sandbox does."""
    real_mkdir = Path.mkdir

    def mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == LOCK_NAME:
            raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(self))
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)


@pytest.mark.parametrize(
    ("behind", "exit_code"),
    [(False, 0), (True, 2)],
    ids=["in-sync", "behind"],
)
def test_check_on_read_only_root_returns_the_host_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    read_only_root: None,
    behind: bool,
    exit_code: int,
) -> None:
    root = setup_workspace(tmp_path, monkeypatch, behind=behind)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )
    assert result.exit_code == exit_code
    assert not any("Errno 30" in line for line in result.diagnostics)
    assert not any("INDETERMINATE" in line for line in result.diagnostics)
    assert not (root / LOCK_NAME).exists()


def test_repair_on_read_only_root_still_takes_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_only_root: None
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )
    assert result.exit_code == 3
    assert any("Errno 30" in line for line in result.diagnostics)


def test_check_reports_a_live_repair_holder_and_leaves_its_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    lock = root / LOCK_NAME
    lock.mkdir()
    holder = (
        f"pid={os.getpid()}\nhost={socket.gethostname()}\n"
        "started_at=2026-10-09T00:00:00Z\nholder=host-reconcile\n"
    )
    (lock / "holder").write_text(holder)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check", max_holder_age_s=10**9)
    )
    assert result.exit_code == 4
    assert (lock / "holder").read_text() == holder


@pytest.mark.parametrize(
    ("mode", "exit_code"), [("check", 0), ("repair", 3)], ids=["check", "repair"]
)
def test_stale_lock_on_read_only_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: Literal["check", "repair"],
    exit_code: int,
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    lock = root / LOCK_NAME
    lock.mkdir()
    (lock / "holder").write_text(f"pid=999999999\nhost={socket.gethostname()}\n")

    def rmtree(path: object, *args: object, **kwargs: object) -> None:
        raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(path))

    monkeypatch.setattr(handler_module.shutil, "rmtree", rmtree)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, mode)
    )
    assert result.exit_code == exit_code
    assert lock.exists()


NOT_WRITABLE = "clone=omnimarket not refreshed, not writable"


def _modes(top: Path) -> list[tuple[Path, int]]:
    return [(p, stat.S_IMODE(p.stat().st_mode)) for p in [top, *top.rglob("*")]]


@pytest.fixture
def unwritable(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Make a real clone's ``.git`` read-only, for every user the test runs as."""
    saved: list[tuple[Path, int]] = []

    def make(git_dir: Path) -> None:
        found = _modes(git_dir)
        saved.extend(found)
        for path, mode in found:
            path.chmod(mode & ~0o222)
        if not os.access(git_dir, os.W_OK):
            return
        # This user may write whatever the mode says: fail the writes the way a
        # read-only file system fails them.
        real_open = Path.open
        real_command = handler_module._ReconcilePass.command

        def open_(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if self.is_relative_to(git_dir) and set(mode) & set("wax+"):
                raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(self))
            return real_open(self, mode, *args, **kwargs)

        def command_(self: Any, args: list[str], **kwargs: Any) -> Any:
            if args[:2] == ["test", "-w"] and args[2] == str(git_dir):
                return subprocess.CompletedProcess(args, 1, "", "")
            return real_command(self, args, **kwargs)

        monkeypatch.setattr(Path, "open", open_)
        monkeypatch.setattr(handler_module._ReconcilePass, "command", command_)

    yield make
    for path, mode in saved:
        path.chmod(mode)


def sync_locks(clone: Path) -> list[Path]:
    return [clone / ".git/refs" / SYNC_LOCK_NAME, clone / ".git" / SYNC_LOCK_NAME]


def installed_at_head(root: Path) -> None:
    """Record the dispatch venv at the workspace's commit, so only the clones decide."""
    site = root / ".onex-dispatch-venv/lib/python3.12/site-packages"
    head = run_git(root / "omnimarket", "rev-parse", "HEAD")
    (site / "installed-commit").write_text(head)


def check_entry_point(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, list[str]]:
    installed_at_head(root)
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_reconcile_effect.__main__.ContractEventPublisher",
        RecordingPublisher,
    )
    code = main(["--check", "--omni-home", str(root)])
    lines = capsys.readouterr().err.splitlines()
    return code, lines


@pytest.mark.parametrize("locks_present", [True, False], ids=["present", "absent"])
def test_check_names_a_read_only_clone_and_finds_no_fault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    unwritable: Any,
    locks_present: bool,
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    if locks_present:
        for lock in sync_locks(clone):
            lock.touch()
    unwritable(clone / ".git")

    code, lines = check_entry_point(root, monkeypatch, capsys)

    assert [line for line in lines if "REFUSED" in line] == []
    assert code == 0
    assert [line for line in lines if NOT_WRITABLE in line] == [
        f"[reconcile-host] {NOT_WRITABLE}"
    ]
    assert [lock.exists() for lock in sync_locks(clone)] == [locks_present] * 2


def test_check_writes_no_clone_lock_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = workspace(tmp_path, monkeypatch)

    code, lines = check_entry_point(root, monkeypatch, capsys)

    assert code == 0
    assert not any("not writable" in line for line in lines)
    for name in ("omnibase_infra", "omnimarket"):
        assert [lock.exists() for lock in sync_locks(root / name)] == [False, False]


def test_check_of_a_cut_read_only_clone_still_names_the_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unwritable: Any
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    boundary = cut(clone)
    installed_at_head(root)
    unwritable(clone / ".git")

    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )

    assert history_lines(result) == [
        f"history cut short: clone=omnimarket cut_at={CUT_AT_TEXT} "
        f"boundary={boundary}; check mode changes nothing"
    ]
    assert result.exit_code == 2


@pytest.mark.parametrize("locks_present", [True, False], ids=["present", "absent"])
def test_repair_reports_a_read_only_clone_as_a_fault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unwritable: Any,
    locks_present: bool,
) -> None:
    root = workspace(tmp_path, monkeypatch)
    clone = root / "omnimarket"
    if locks_present:
        for lock in sync_locks(clone):
            lock.touch()
    installed_at_head(root)
    unwritable(clone / ".git")

    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    assert any(
        line.startswith("REFUSED refresh: clone=omnimarket; not refreshed: ")
        for line in result.diagnostics
    )
    assert result.exit_code == 2


def test_check_keeps_the_refusal_for_a_held_clone_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    installed_at_head(root)
    lock = sync_locks(root / "omnimarket")[0]
    with lock.open("w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
            command(root, "check", step_timeout_s=2)
        )

    assert any(
        line == "REFUSED refresh: clone=omnimarket; not refreshed: "
        "the clone's sync lock stayed held"
        for line in result.diagnostics
    )
    assert result.exit_code == 2


def test_check_keeps_the_refusal_for_any_other_lock_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = workspace(tmp_path, monkeypatch)
    installed_at_head(root)
    lock = sync_locks(root / "omnimarket")[0]
    lock.touch()
    real_open = Path.open

    def open_(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == lock:
            raise OSError(errno.EIO, os.strerror(errno.EIO), str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )

    assert any(
        line.startswith("REFUSED refresh: clone=omnimarket; not refreshed: ")
        for line in result.diagnostics
    )
    assert result.exit_code == 2
