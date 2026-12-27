# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Trim finished lane runs in place: the git copy and the ledger snapshot go, the folders and results stay (OMN-26044)."""

from __future__ import annotations

import errno
import json
import os
import re
import stat
import subprocess
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_pass import (
    _Pass,
    describe_error,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    LaneLedgerState,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelAgeClass,
    ModelRetentionItem,
    ModelTrimRule,
)

_DAY = 86400.0
RECORD_NAME = "trimmed.json"


def changed_at(info: os.stat_result) -> float:
    """When a path last changed: the newer of its modification and status change times."""
    return max(info.st_mtime, info.st_ctime)


@dataclass(frozen=True)
class _Survey:
    newest: float
    special: bool
    nested_git: bool


def _survey(folder: Path, device: int) -> _Survey:
    """One walk of a folder, symlinks below it not followed; a ``.git`` below the folder's own is a nested repository."""
    info = folder.stat()  # a held path is itself a link to the folder
    newest = changed_at(info)
    special = info.st_dev != device
    nested = False
    stack = [folder]
    while stack:
        current = stack.pop()
        names: dict[str, bool] = {}
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    child = entry.stat(follow_symlinks=False)
                    newest = max(newest, changed_at(child))
                    mode = child.st_mode
                    if child.st_dev != device or stat.S_ISSOCK(mode):
                        special = True
                    if stat.S_ISFIFO(mode) or stat.S_ISBLK(mode) or stat.S_ISCHR(mode):
                        special = True
                    if entry.name == ".git" and current != folder:
                        nested = True
                    names[entry.name] = stat.S_ISDIR(mode)
                    if stat.S_ISDIR(mode):
                        stack.append(Path(entry.path))
            # A bare repository has no ``.git`` entry: it is HEAD beside the objects and refs folders.
            if current not in (folder, folder / ".git") and _is_bare_repository(names):
                nested = True
        except OSError:
            newest = float("inf")  # unreadable counts as just touched
    return _Survey(newest=newest, special=special, nested_git=nested)


def _is_bare_repository(names: dict[str, bool]) -> bool:
    """Whether a folder's entries (name -> is a directory) are those of a bare git repository."""
    return names.get("HEAD") is False and bool(
        names.get("objects") and names.get("refs")
    )


def _hidden_from_status(copy: Path, seconds: float) -> bool | None:
    """Whether the index tells ``git status`` to skip a file that is on disk; None when git failed."""
    listing = _git(copy, seconds, "ls-files", "-v", "-z")
    if listing is None:
        return None
    for line in listing.split("\0"):
        tag, _, name = line.partition(" ")
        # A lower-case tag is assume-unchanged; S is skip-worktree, which a sparse checkout leaves off disk.
        if name and (tag.islower() or (tag == "S" and os.path.lexists(copy / name))):
            return True
    return False


def _left_behind(copy: Path, seconds: float) -> bool | None:
    """Whether this worktree's HEAD has been on a commit no remote holds; None when git failed."""
    seen = _git(copy, seconds, "log", "--walk-reflogs", "--format=%H", "HEAD")
    if seen is None:
        return None
    commits = sorted(set(seen.split()))
    if not commits:
        return False
    local = _git(
        copy, seconds, "rev-list", "--max-count=1", *commits, "--not", "--remotes"
    )
    return None if local is None else bool(local)


def _has_linked_worktrees(dot_git: Path) -> bool | None:
    """Whether a clone of its own serves worktrees, which lose their repository with it; None when unreadable."""
    try:
        with os.scandir(dot_git / "worktrees") as entries:
            return any(True for _ in entries)
    except FileNotFoundError:
        return False
    except OSError:
        return None


def _git(copy: Path, seconds: float, *args: str) -> str | None:
    """The stripped output of one read-only git command in the copy, or None when it failed."""
    try:
        done = subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "-C",
                str(copy),
                *args,
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _copy_guard(copy: Path, seconds: float) -> tuple[str | None, dict[str, str]]:
    """Why the git copy must stay whole, or None with what it was checked out at."""
    dot_git = copy / ".git"
    if not dot_git.exists():
        return "not_a_git_copy", {}
    head = _git(copy, seconds, "rev-parse", "HEAD")
    changes = _git(copy, seconds, "status", "--porcelain", "--untracked-files=normal")
    hidden = _hidden_from_status(copy, seconds)
    if head is None or changes is None or hidden is None:
        return "git_unreadable", {}
    if changes or hidden:
        return "uncommitted_changes", {}
    on_remote = _git(
        copy, seconds, "for-each-ref", "--count=1", "--contains", head, "refs/remotes"
    )
    if on_remote is None:
        return "git_unreadable", {}
    left = _left_behind(copy, seconds)
    if left is None:
        return "git_unreadable", {}
    if not on_remote or left:
        return "unpushed_commit", {}
    if dot_git.is_dir():
        # A clone of its own holds its branches, tags, other refs, reflogs and stashes nowhere else.
        local = _git(
            copy,
            seconds,
            "log",
            "--all",
            "--reflog",
            "--not",
            "--remotes",
            "-1",
            "--format=%H",
        )
        stashed = _git(copy, seconds, "stash", "list")
        served = _has_linked_worktrees(dot_git)
        if local is None or stashed is None or served is None:
            return "git_unreadable", {}
        if served:
            return "linked_worktrees", {}
        if local or stashed:
            return "unpushed_commit", {}
    return None, {
        "head": head,
        "branch": _git(copy, seconds, "symbolic-ref", "-q", "--short", "HEAD") or "",
        "git_dir": _git(copy, seconds, "rev-parse", "--git-common-dir") or "",
    }


def _write_record(path: Path, text: str) -> None:
    """Write the trim record, refusing (OSError) a symbolic or hard link, so nothing outside the run is written."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as record:
        # Truncate only after the check: another name of the same file may be outside the run.
        if os.fstat(record.fileno()).st_nlink > 1:
            raise OSError(errno.EMLINK, "trim record has another name", str(path))
        record.truncate(0)
        record.write(text)


def _context_targets(trim: ModelTrimRule, context: Path) -> list[Path]:
    """What a trim of this run would remove from the context folder."""
    return [
        context / name
        for name in trim.context_drop_names
        if os.path.lexists(context / name)
    ]


def _copy_targets(trim: ModelTrimRule, copy: Path) -> list[Path]:
    """What a trim would remove from the git copy; ``.git`` goes last, so a half-done trim still names its commit."""
    if copy.is_symlink() or not copy.is_dir():
        return []
    return sorted(
        (c for c in copy.iterdir() if c.name not in trim.copy_keep_names),
        key=lambda c: (c.name == ".git", c.name),
    )


def _judge(
    context: Path,
    copy: Path | None,
    *,
    cutoff: float,
    device: int,
    guard_copy: bool,
    git_seconds: float,
) -> tuple[str | None, dict[str, str]]:
    """Why the run's folders must stay whole now, or None with what the copy was checked out at.

    ``context`` and ``copy`` are held paths: what is judged is what the trim removes from, whatever a name leads to meanwhile.
    """
    surveys = [_survey(context, device)]
    if copy is not None:
        surveys.append(_survey(copy, device))
    if any(s.newest >= cutoff for s in surveys):
        return "too_new", {}
    if any(s.special for s in surveys):
        return "special_file", {}
    if any(s.nested_git for s in surveys):
        return "nested_git", {}
    if guard_copy and copy is not None:
        return _copy_guard(copy, git_seconds)
    return None, {}


_HELD_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def _open_chain(folder: Path) -> Iterator[list[int]]:
    """A handle on every folder from the filesystem root down to ``folder``, none opened through a link (OSError)."""
    if folder.parent == folder:
        fd = os.open(folder, _HELD_FLAGS)
        try:
            yield [fd]
        finally:
            os.close(fd)
        return
    with _open_chain(folder.parent) as above:
        fd = os.open(folder.name, _HELD_FLAGS, dir_fd=above[-1])
        try:
            yield [*above, fd]
        finally:
            os.close(fd)


@contextmanager
def _pinned(folders: list[Path]) -> Iterator[dict[Path, list[int]]]:
    """Hold the whole path of each folder; a later swap of any name on it cannot move what the handles reach."""
    with ExitStack() as opened:
        yield {
            folder: opened.enter_context(_open_chain(folder.absolute()))
            for folder in folders
        }


def _held(chain: list[int]) -> Path:
    """A path to the folder a chain ends at, through its handle and not through its name; git, a child process, can follow it too."""
    return Path(f"/proc/{os.getpid()}/fd/{chain[-1]}")


def _still_named(folder: Path, chain: list[int]) -> bool:
    """Whether every name on the path still leads, without a link, to the folder that was opened."""
    try:
        with _pinned([folder]) as again:
            now = [os.fstat(fd) for fd in again[folder]]
    except OSError:
        return False
    return [(i.st_dev, i.st_ino) for i in now] == [
        (i.st_dev, i.st_ino) for i in (os.fstat(fd) for fd in chain)
    ]


def trim_runs(
    age: ModelAgeClass,
    trim: ModelTrimRule,
    *,
    now: float,
    uid: int,
    dry_run: bool,
    held: set[str],
    held_now: Callable[[], set[str] | None],
    live: set[str],
    mounts: set[str],
    states: dict[str, LaneLedgerState],
    out: _Pass,
    git_seconds: float,
    size_of: Callable[[Path], int | None],
    remove: Callable[[Path, int], None],
) -> None:
    """Trim every finished run of the class, the oldest first, up to the rule's bound."""
    root = Path(age.root)
    out.begin(age.name)
    if not root.is_dir():
        out.absent.append(age.root)
        return
    cutoff = now - age.keep_days * _DAY
    device = root.lstat().st_dev
    pattern = re.compile(trim.lane_pattern)
    contexts: list[tuple[float, str, Path]] = []
    for entry in root.iterdir():
        if not entry.name.endswith(trim.context_suffix):
            continue
        if entry.is_symlink() or not entry.is_dir():
            continue
        contexts.append((entry.lstat().st_mtime, entry.name, entry))
    contexts.sort()
    trimmed = 0
    for position, (_, name, context) in enumerate(contexts):
        if out.spent():
            out.errors.append(f"{age.name}: time budget spent")
            out.budget_spent(age.name, len(contexts) - position)
            break
        run = name.removesuffix(trim.context_suffix)
        copy = root / run
        match = pattern.fullmatch(run)
        dropped = _context_targets(trim, context)
        emptied = _copy_targets(trim, copy)
        if not dropped and not emptied:
            continue  # already trimmed
        keep_path = str(copy if copy.is_dir() else context)
        reason: str | None = None
        record: dict[str, str] = {}
        if context.lstat().st_uid != uid or (
            copy.is_dir() and copy.lstat().st_uid != uid
        ):
            reason = "foreign_owner"
        elif match is None:
            reason = "lane_unnamed"
        elif run in held or name in held:
            reason = "held_by_process"
        elif any(
            source == str(path) or source.startswith(f"{path}/")
            for source in mounts
            for path in (copy, context)
        ):
            reason = "mounted_by_container"
        elif any(lane in run for lane in live):
            reason = "live_lane"
        elif not (context / trim.prompt_file).is_file():
            reason = "not_a_lane_run"
        elif not any((context / mark).is_file() for mark in trim.finished_markers):
            reason = "not_finished"
        else:
            state = states.get(match.group("lane"))
            if (
                state is not None
                and state.claim is not None
                and (state.terminal is None or state.claim > state.terminal)
            ):
                reason = "lane_open"
            elif trimmed >= trim.max_runs_per_pass:
                reason = "batch_limit"
        judge = partial(
            _judge,
            cutoff=cutoff,
            device=device,
            guard_copy=bool(emptied),
            git_seconds=git_seconds,
        )
        if reason is not None:
            out.keep(age.name, keep_path, reason)
            continue
        try:
            # Held from before the first survey: a folder swapped later is told apart from the one surveyed.
            has_copy = copy.is_dir() and not copy.is_symlink()
            with _pinned([context, *([copy] if has_copy else [])]) as pinned:
                held_context = _held(pinned[context])
                held_copy = _held(pinned[copy]) if has_copy else None
                reason, record = judge(held_context, held_copy)
                if reason is not None:
                    out.keep(age.name, keep_path, reason)
                    continue
                read = {
                    folder: [
                        size_of(_held(pinned[folder]) / path.name) for path in paths
                    ]
                    for folder, paths in ((copy, emptied), (context, dropped))
                    if paths
                }
                if any(size is None for found in read.values() for size in found):
                    out.keep(age.name, keep_path, "scan_budget")
                    out.errors.append(
                        f"{keep_path}: size read did not finish; run kept"
                    )
                    continue
                sizes = {
                    folder: sum(size or 0 for size in found)
                    for folder, found in read.items()
                }
                items = [
                    ModelRetentionItem(
                        class_name=age.name,
                        path=str(folder),
                        bytes=size,
                        action="trim",
                        finished_by="marker",
                    )
                    for folder, size in sizes.items()
                ]
                if dry_run:
                    trimmed += 1
                    for item in items:
                        out.propose(item)
                    continue
                # Judged again: the survey, git and the size read take long enough for the run to change.
                seen = held_now()
                if seen is None:
                    out.errors.append(f"{keep_path}: process table unreadable")
                if seen is None or run in seen or name in seen:
                    out.keep(age.name, keep_path, "held_by_process")
                    continue
                if judge(held_context, held_copy) != (None, record) or not all(
                    _still_named(folder, chain) for folder, chain in pinned.items()
                ):
                    out.keep(age.name, keep_path, "changed_under_pass")
                    continue
                trimmed += 1
                for item in items:
                    out.propose(item)
                # The record is written first: it says what the copy was, even if the removal stops half way.
                _write_record(
                    _held(pinned[context]) / RECORD_NAME,
                    json.dumps(
                        {
                            "consent": trim.consent,
                            "at": datetime.fromtimestamp(now, UTC).isoformat(),
                            "dropped": [p.name for p in (*dropped, *emptied)],
                            **record,
                        },
                        sort_keys=True,
                    )
                    + "\n",
                )
                for path in (*emptied, *dropped):
                    remove(_held(pinned[path.parent]) / path.name, uid)
        except OSError as exc:
            out.errors.append(f"{keep_path}: {describe_error(exc)}")
            continue
        for folder, size in sizes.items():
            out.done(age.name, size, str(folder))
