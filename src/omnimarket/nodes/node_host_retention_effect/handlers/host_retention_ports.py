# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports and real adapters for the host retention node.

Every external effect (docker, uv, the filesystem and the lane liveness scan) is behind a port so
that tests inject fakes. The real adapters shell out with an argv list (never ``shell=True``),
capture output and time out after 120 seconds.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from omnimarket.handlers.ledger_row_grammar import parse_row
from omnimarket.nodes.node_host_retention_effect.models.model_docker_container_query import (
    CONTAINER_INSPECT_ARGV,
    CONTAINER_LIST_ARGV,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelDiskReading,
    ModelLedgerLoader,
    ModelUvArchiveEntry,
)
from omnimarket.nodes.node_retention_cleanup.handlers.archive_root_setting import (
    stored_archive_root,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_file_retention import (
    _ensure_archive,
    _has_marker,
    _is_protected,
    _verify_archive,
    load_file_policy,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
    read_process_references,
)


class NotFinishedError(OSError):
    """A command that did not answer in time; what it started may still be going on."""


def _run(
    argv: list[str], *, timeout_s: float, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run one argv; a missing binary or a timeout is an OSError, never a crash of the pass."""
    try:
        return subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise NotFinishedError(
            f"{argv[0]} {argv[1]}: no answer in {timeout_s:.0f} s"
        ) from None
    except FileNotFoundError:
        raise OSError(f"{argv[0]}: not installed") from None


def read_references_portable() -> ProcessReferences | None:
    """The live process references, read from ``/proc`` or, without it, from ``ps``.

    The command line of a process names any path it works in as an argument; a working directory
    alone is not seen on macOS.
    """
    found = read_process_references()
    if found is not None:
        return found
    try:
        proc = _run(["ps", "-axww", "-o", "command="], timeout_s=20)
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    lines = [line for line in proc.stdout.splitlines() if line]
    return ProcessReferences(blobs=list(lines), commands=list(lines))


class RemovalDeniedError(OSError):
    """``rm`` was refused only over files another user holds; ``paths`` names them and they are left (OMN-28189)."""

    def __init__(self, paths: tuple[str, ...]) -> None:
        super().__init__(
            errno.EACCES, "removal denied over another user's files", paths[0]
        )
        self.paths = paths


#: One line of GNU ``rm`` that was refused for permission.
_RM_DENIED = re.compile(r"rm: cannot remove .+: Permission denied")

# The runner user seals a CI env read-only (``chmod -R a-w``), so it lifts its own write bit before it removes; a symlink is
# never followed. When rm still fails, the entries under the path that another user owns are printed for the caller.
_REMOVE_SCRIPT = (
    'p="$HOME/$1"; nice=""; command -v ionice >/dev/null && nice="ionice -c3"; '
    '[ -L "$p" ] || $nice chmod -R u+w -- "$p" 2>/dev/null; '
    '$nice rm -rf -- "$p"; rc=$?; '
    '[ "$rc" -eq 0 ] || find "$p" ! -user "$(id -u)" -print 2>/dev/null | head -n 20; '
    'exit "$rc"'
)


class CiHostStatePort(Protocol):
    """Runner activity and the folders its user can see."""

    def mount_stats(
        self, container: str, user: str, roots: Sequence[tuple[Path, str]]
    ) -> subprocess.CompletedProcess[str]:
        """Read the device and inode of each container path in order."""
        ...

    def is_idle(self, container: str) -> bool | None:  # None = state could not be read
        ...

    def between_jobs(self, container: str, setup_seconds: int) -> bool:
        """No job runs, or one began at most ``setup_seconds`` ago and has not reached a step of its own."""
        ...


class CiHostRemovePort(Protocol):
    """Remove a path under the home of a runner container user."""

    def remove(
        self,
        container: str,
        user: str,
        home_relative_path: str,
        timeout_s: float | None = None,
    ) -> None:  # raises OSError on failure
        ...

    def set_aside(
        self,
        container: str,
        user: str,
        container_root: str,
        names: Sequence[str],
        aside: str,
    ) -> None:  # raises OSError on failure
        """Rename direct entries of a mounted folder into ``aside``, a path under the same folder."""
        ...


class UvCachePort(Protocol):
    """Measure and prune a uv cache."""

    def size_bytes(self, uv_binary: str, cache_dir: str, timeout_s: float) -> int: ...

    def prune(
        self, uv_binary: str, cache_dir: str, ci: bool, timeout_s: float
    ) -> None:  # raises OSError on failure
        ...


class UvArchivePort(Protocol):
    """Scan and remove whole entries of a uv cache bucket."""

    def scan(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> list[ModelUvArchiveEntry]:
        """List entries; raises OSError on failure or past the deadline.

        When ``marker_suffix`` is given, a non-directory named ``<entry><suffix>`` beside the folder
        ``<entry>`` belongs to that entry and is not listed; every other non-directory is listed special.
        """

    def walk(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> Iterator[ModelUvArchiveEntry]:
        """Yield entries one at a time, oldest first; may raise ScanIncompleteError after some were yielded."""

    def remove(
        self, bucket_dir: str, name: str, marker_suffix: str | None = None
    ) -> None:
        """Remove one entry; raises OSError on failure.

        When ``marker_suffix`` is given, the marker beside the entry (``<entry><suffix>``) is unlinked
        before the folder, so a half-removed entry never keeps a marker that says it is complete.
        """


class LaneLivenessPort(Protocol):
    """Which lanes are live."""

    def live_lanes(
        self, run_roots: Sequence[str], receipt_roots: Sequence[str]
    ) -> set[str] | None:  # None = unreadable
        ...


_DATED_ROW_TYPES = frozenset({"CLAIM", "TERMINAL"})
_LOADER_ANSWERED_EXITS = (
    0,
    10,
)  # the rows loader's node answer and its counted file fallback


class LaneClosurePort(Protocol):
    """The newest CLAIM and TERMINAL of each lane, read from the rolling work ledger."""

    def lane_states(
        self, loader: ModelLedgerLoader
    ) -> dict[str, LaneLedgerState] | None:
        """lane -> epoch seconds of its newest CLAIM and of its newest TERMINAL in the
        window; None when the ledger could not be read."""


@dataclass(frozen=True)
class ReceiptReading:
    """What the receipt files matched in one lane's receipt root say.

    ``files`` counts every matched path; ``unreadable`` counts those that could not be parsed or are
    not plain regular files; ``not_final`` counts parsed receipts whose JSON ``final`` is false;
    ``newest_mtime`` is the newest mtime over the matched files, 0.0 when there are none.
    """

    files: int
    unreadable: int
    not_final: int
    newest_mtime: float


class LaneReceiptsPort(Protocol):
    """Read the receipt files of one lane."""

    def read(self, root: str, pattern: str) -> ReceiptReading: ...


class ContainerMountPort(Protocol):
    """The host paths that running containers bind-mount."""

    def mount_sources(self) -> set[str] | None:  # None = unreadable
        ...


class SupersededFolderPort(Protocol):
    """What the removal of a superseded cache folder reads and does."""

    def mount_sources(self) -> set[str] | None:  # None = unreadable
        """The mount sources of every container, running or stopped."""
        ...

    def unseen_holder(self, owner_uid: int) -> bool | None:  # None = unreadable
        """True when a process of ``owner_uid`` runs outside every container."""
        ...

    def empty_as(
        self, folder: str, uid: int, gid: int, image: str, timeout_s: float
    ) -> None:  # raises OSError on failure
        """Delete everything inside ``folder`` from a throwaway container running as ``uid``."""
        ...


class UnitFilesPort(Protocol):
    """The text of every installed unit file under the declared unit directories."""

    def unit_texts(self, roots: Sequence[str]) -> list[str] | None:  # None = unreadable
        ...


class DiskPort(Protocol):
    """Read disk usage for a path."""

    def reading(self, path: str) -> ModelDiskReading: ...


class PreCommitStorePort(Protocol):
    """Forget a repository path in the pre-commit store's index.

    Takes the store lock, deletes the rows whose path is repo_path; "locked" when the lock is
    held by another process; "unreferenced" when no row named the path.
    """

    def forget(
        self, index_db: str, repo_path: str
    ) -> Literal["forgotten", "unreferenced", "locked"]: ...


class ArchivePort(Protocol):
    """Verified copies of aging entries, written outside the trees the pass removes."""

    def root(self, host: str) -> Path | None:
        """The archive root, or None when none is declared or it is not a directory."""

    def archive(self, source: Path, dest: Path) -> int:
        """Leave a verified copy of ``source`` at ``dest``; return its size in bytes."""

    def verify(self, source: Path, dest: Path) -> None:
        """Raise OSError when the copy at ``dest`` does not match ``source``."""

    def synced(self, dest: Path) -> bool:
        """True when the copy at ``dest`` is known to have reached its sync target."""

    def archivable(self, source: Path) -> bool:
        """True when everything under ``source`` goes into the copy: no symlink and nothing the archive code leaves out."""

    def save_evidence(
        self, source: Path, dest_dir: Path, globs: Sequence[str], max_bytes: int
    ) -> int:
        """Copy the small evidence files of ``source`` named by ``globs`` into ``dest_dir``, read back; return the bytes copied."""


_SECRET_NAME_PARTS = (
    "secret",
    "token",
    "credential",
    "password",
    "passwd",
    "id_rsa",
    ".pem",
    ".key",
    ".env",
)


def _secret_named(name: str) -> bool:
    """True for a file name that may hold a secret: such a file is never copied as evidence."""
    lowered = name.lower()
    return any(part in lowered for part in _SECRET_NAME_PARTS)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_evidence(
    source: Path, dest_dir: Path, globs: Sequence[str], max_bytes: int
) -> int:
    """Copy the regular files of ``source`` that ``globs`` name into ``dest_dir``, each read back by checksum.

    A glob is relative to ``source``. A symlink, a file under a symlinked folder, a file whose name may hold a secret and a
    file that would take the total past ``max_bytes`` are left out; a copy whose read-back differs raises ``OSError`` and the
    caller keeps the folder. Returns the bytes copied.
    """
    real_source = Path(os.path.realpath(source))
    seen: set[Path] = set()
    total = 0
    for pattern in globs:
        for candidate in sorted(source.glob(pattern)):
            if candidate in seen:
                continue
            seen.add(candidate)
            if (
                candidate.is_symlink()
                or not candidate.is_file()
                or _secret_named(candidate.name)
                or Path(os.path.realpath(candidate)).parent.parts[
                    : len(real_source.parts)
                ]
                != real_source.parts
            ):
                continue
            size = candidate.stat().st_size
            if total + size > max_bytes:
                continue
            target = dest_dir / candidate.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".partial")
            shutil.copyfile(candidate, partial)
            if _sha256(partial) != _sha256(candidate):
                partial.unlink(missing_ok=True)
                raise OSError(f"{candidate}: evidence copy differs on read-back")
            os.replace(partial, target)
            total += size
    return total


def _is_gitlink_file(path: Path) -> bool:
    """True for a worktree's ``.git`` pointer: a regular file whose first line is ``gitdir: <path>``."""
    if path.name != ".git" or path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            return handle.read(8).startswith(b"gitdir: ")
    except OSError:
        return False


class DockerCiHostState:
    """A runner is idle when no ``Runner.Worker`` process is running in the container."""

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s

    def mount_stats(
        self, container: str, user: str, roots: Sequence[tuple[Path, str]]
    ) -> subprocess.CompletedProcess[str]:
        """Read every mount in one exec, as the same user and relative to the same home as removal."""
        return _run(
            [
                "docker",
                "exec",
                "--user",
                user,
                container,
                "sh",
                "-c",
                'for root do stat -c "%d:%i" -- "$HOME/$root" || exit 1; done',
                "sh",
                *(relative for _, relative in roots),
            ],
            timeout_s=self.timeout_s,
        )

    def _top(self, container: str, columns: str) -> str | None:
        try:
            proc = _run(
                ["docker", "top", container, "-eo", columns], timeout_s=self.timeout_s
            )
        except OSError:
            return None
        return proc.stdout if proc.returncode == 0 else None

    def is_idle(self, container: str) -> bool | None:
        top = self._top(container, "pid,args")
        return None if top is None else "Runner.Worker" not in top

    def between_jobs(self, container: str, setup_seconds: int) -> bool:
        """False too when the state could not be read: an unread runner is never touched."""
        top = self._top(container, "pid,etimes,args")
        if not top or not top.strip():
            return False
        for line in top.splitlines():
            if "Runner.Worker" not in line:
                continue
            _, _, rest = line.strip().partition(" ")
            age, _, _ = rest.strip().partition(" ")
            if not age.isdigit() or int(age) > setup_seconds:
                return False
        return True


class DockerCiHostRemove:
    """Remove one path under a runner container user's home, as that user, after refusing unsafe paths.

    The path is passed to ``sh`` as an argument (never spliced into the script) and joined to ``$HOME`` inside the container.
    """

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s

    def remove(
        self,
        container: str,
        user: str,
        home_relative_path: str,
        timeout_s: float | None = None,
    ) -> None:
        path = home_relative_path
        parts = [part for part in path.split("/") if part]
        if not path or path.startswith("/"):
            raise OSError(f"{path!r} is not a path relative to the home")
        if os.path.normpath(path) != path or ".." in parts:
            raise OSError(f"{path!r} is not normalised or has a '..' component")
        if len(parts) < 2:
            raise OSError(f"{path!r} has fewer than two components")
        proc = _run(
            [
                "docker",
                "exec",
                "--user",
                user,
                container,
                "sh",
                "-c",
                _REMOVE_SCRIPT,
                "sh",
                path,
            ],
            timeout_s=timeout_s or self.timeout_s,
        )
        if proc.returncode != 0:
            foreign = tuple(line for line in proc.stdout.splitlines() if line)
            refused = [line for line in proc.stderr.splitlines() if line]
            if foreign and refused and all(map(_RM_DENIED.fullmatch, refused)):
                raise RemovalDeniedError(foreign)
            raise OSError(proc.stderr[:200])

    def set_aside(
        self,
        container: str,
        user: str,
        container_root: str,
        names: Sequence[str],
        aside: str,
    ) -> None:
        """Rename the named direct entries into a new folder under ``aside``, as the runner's user.

        Both paths are in one mount, so each move is a rename and takes no longer for a large entry. A name that is gone is skipped.
        """
        for path in (container_root, aside):
            if not path or path.startswith("/") or os.path.normpath(path) != path:
                raise OSError(f"{path!r} is not a plain path relative to the home")
        for name in names:
            if not name or "/" in name or name in (".", ".."):
                raise OSError(f"{name!r} is not the name of a direct entry")
        proc = _run(
            [
                "docker",
                "exec",
                "--user",
                user,
                container,
                "sh",
                "-c",
                'root="$HOME/$1"; aside="$HOME/$2"; shift 2; '
                'mkdir -p -- "$aside" && dest="$(mktemp -d "$aside/XXXXXX")" || exit 1; '
                'for name in "$@"; do e="$root/$name"; [ -e "$e" ] || continue; '
                # A folder moved to another parent needs its own write bit.
                '[ -L "$e" ] || [ ! -d "$e" ] || chmod u+w -- "$e" 2>/dev/null; '
                'mv -- "$e" "$dest/" || exit 1; done',
                "sh",
                container_root,
                aside,
                *names,
            ],
            timeout_s=self.timeout_s,
        )
        if proc.returncode != 0:
            raise OSError(proc.stderr[:200])


class ProcessUvCache:
    """Measure and prune a uv cache with the ``uv`` binary."""

    def size_bytes(self, uv_binary: str, cache_dir: str, timeout_s: float) -> int:
        env = {**os.environ, "UV_CACHE_DIR": cache_dir}
        proc = _run(
            [os.path.expanduser(uv_binary), "cache", "size"],
            timeout_s=timeout_s,
            env=env,
        )
        if proc.returncode != 0:
            raise OSError(proc.stderr[:200])
        match = re.search(r"\d+", proc.stdout)
        if not match:
            raise OSError("no integer in uv cache size output")
        return int(match.group(0))

    def prune(self, uv_binary: str, cache_dir: str, ci: bool, timeout_s: float) -> None:
        # uv takes the cache lock shared for the whole life of every `uv run` and exclusive for a prune, so a prune waits
        # until no uv process uses the cache. A lab host always has one (measured on a lab host 2026-12-18: two `uv run`
        # processes held the lock shared), so the prune waited out uv's own 300 s lock timeout and failed every pass.
        # The wait is bounded here and an in-use cache is a reading, not a failure; `--force` is never passed, because
        # it removes entries a running install may be reading.
        env = {**os.environ, "UV_CACHE_DIR": cache_dir}
        env["UV_LOCK_TIMEOUT"] = str(PRUNE_LOCK_WAIT_S)
        argv = [os.path.expanduser(uv_binary), "cache", "prune"]
        if ci:
            argv.append("--ci")
        proc = _run(argv, timeout_s=timeout_s, env=env)
        if proc.returncode != 0:
            if _IN_USE.search(proc.stderr):
                raise UvCacheInUseError(proc.stderr[-200:])
            # uv stops the whole prune at the first entry it cannot remove (OMN-26097: a lab host's cache held 4,794
            # entries a root process wrote), so the error names that entry instead of only the cache.
            if denied := _DENIED.search(proc.stderr):
                raise PermissionError(
                    errno.EACCES, "uv cache prune: entry not removable", denied.group(1)
                )
            raise OSError(proc.stderr[:200])


#: How long a prune waits for the uv cache lock before it reads the cache as in use (seconds).
PRUNE_LOCK_WAIT_S = 30
#: What uv prints when it gave up waiting for the cache lock (uv 0.11 and 0.12).
_IN_USE = re.compile(
    r"Timeout \(\d+s\) when waiting for lock|Cache is currently in-use"
)


#: What uv prints when one entry of the prune cannot be removed; group 1 is the entry.
_DENIED = re.compile(
    r"failed to remove (?:file|directory) `([^`]+)`: Permission denied"
)


class UvCacheInUseError(OSError):
    """``uv cache prune`` found the cache in use by another uv process and did not prune it."""


class ScanIncompleteError(OSError):
    """A bucket scan that met an unreadable tree or its time budget; ``entries`` are the entries read whole before it.

    ``errno`` and ``filename`` name the first failure. The caller records it and still works on ``entries``, so one failing
    tree or a spent budget never discards the rest of the bucket.
    """

    def __init__(
        self,
        code: int,
        message: str,
        filename: str,
        *,
        entries: list[ModelUvArchiveEntry],
    ) -> None:
        super().__init__(code, message, filename)
        self.entries = entries


class ScanDeadlineError(ScanIncompleteError):
    """The scan ran out of its time budget with every tree it met readable."""


class FilesystemUvArchive:
    """Scan and remove whole entries of a uv cache bucket on the filesystem.

    An entry is a folder ``depth`` levels under the bucket (1: ``archive-v0/<id>``; 2: ``git-v0/checkouts/<repo>/<rev>``),
    named by its path relative to the bucket. When ``marker_suffix`` is given (uv 0.13 writes a ``.ok`` marker beside every
    git checkout), a marker whose stem is a sibling folder belongs to that entry: the scan does not report it and a removal
    unlinks it before the folder. Any other non-directory is reported special. Nothing is followed through a symlink.
    """

    def scan(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> list[ModelUvArchiveEntry]:
        """Every entry of the bucket. An unreadable entry or a scan past the deadline raises ScanIncompleteError carrying the entries read."""
        entries: list[ModelUvArchiveEntry] = []
        try:
            entries.extend(self.walk(bucket_dir, depth, timeout_s, marker_suffix))
        except ScanIncompleteError as exc:
            raise type(exc)(
                exc.errno or errno.EIO,
                exc.strerror or "scan incomplete",
                str(exc.filename),
                entries=entries,
            ) from None
        return entries

    def walk(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> Iterator[ModelUvArchiveEntry]:
        """Yield each whole entry as soon as it is measured, the entry folder with the oldest own mtime first, so the caller can remove it before the next is read.

        An unreadable tree is recorded and the walk goes on; once the walk is done a ScanIncompleteError names the first one.
        Past ``timeout_s`` the ScanIncompleteError (ETIMEDOUT) is raised at once, after the entries already yielded.
        """
        deadline = time.monotonic() + timeout_s
        first_failure: list[OSError] = []

        def check_time() -> None:
            if time.monotonic() > deadline:
                if first_failure:  # an unreadable tree outranks the spent budget
                    failure = first_failure[0]
                    raise ScanIncompleteError(
                        failure.errno or errno.EIO,
                        failure.strerror or "unreadable entry",
                        str(failure.filename),
                        entries=[],
                    )
                raise ScanDeadlineError(
                    errno.ETIMEDOUT,
                    "scan past the deadline",
                    bucket_dir,
                    entries=[],
                )

        def special(name: str) -> ModelUvArchiveEntry:
            return ModelUvArchiveEntry(
                name=name, bytes=0, newest_mtime=0.0, linked=False, special=True
            )

        def paired_marker(path: str, entry_name: str, suffix: str) -> bool:
            """The marker ``<stem><suffix>`` of a folder ``<stem>`` beside it (never a symlink)."""
            stem = entry_name[: -len(suffix)]
            if not stem:
                return False
            sibling = os.path.join(path, stem)
            return not os.path.islink(sibling) and os.path.isdir(sibling)

        def walk_failed(exc: OSError) -> None:
            raise exc

        def measure(path: str, name: str) -> ModelUvArchiveEntry:
            """The entry's bytes, newest change and links; a file lost or denied under the walk makes the entry special (kept)."""
            total = 0
            newest = os.lstat(path).st_mtime
            linked = False
            for root, dirs, files in os.walk(
                path, followlinks=False, onerror=walk_failed
            ):
                check_time()
                for child in files:
                    info = os.lstat(os.path.join(root, child))
                    total += info.st_size
                    newest = max(newest, info.st_mtime)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                        linked = True
                for child in dirs:
                    newest = max(newest, os.lstat(os.path.join(root, child)).st_mtime)
            return ModelUvArchiveEntry(
                name=name, bytes=total, newest_mtime=newest, linked=linked
            )

        def own_mtime(item: os.DirEntry[str]) -> tuple[float, str]:
            try:
                return (item.stat(follow_symlinks=False).st_mtime, item.name)
            except OSError:
                return (0.0, item.name)

        def visit(
            path: str, relative: str, level: int
        ) -> Iterator[ModelUvArchiveEntry]:
            with os.scandir(path) as listing:
                children = sorted(listing, key=own_mtime)
            for child in children:
                check_time()
                name = f"{relative}/{child.name}" if relative else child.name
                if not child.is_dir(follow_symlinks=False):
                    if (
                        level >= depth
                        and marker_suffix is not None
                        and child.name.endswith(marker_suffix)
                        and paired_marker(path, child.name, marker_suffix)
                    ):
                        continue  # the marker of the folder beside it: not an entry of its own
                    yield special(name)
                elif level >= depth:
                    try:
                        entry = measure(child.path, name)
                    except ScanIncompleteError:
                        raise
                    except OSError as exc:
                        # One unreadable tree: record it, keep the entry out of the walk and go on with the others.
                        if exc.filename is None:
                            exc.filename = child.path
                        first_failure.append(exc)
                        continue
                    yield entry
                else:
                    yield from visit(child.path, name, level + 1)

        yield from visit(bucket_dir, "", 1)
        if first_failure:
            failure = first_failure[0]
            raise ScanIncompleteError(
                failure.errno or errno.EIO,
                failure.strerror or "unreadable entry",
                str(failure.filename),
                entries=[],
            )

    def remove(
        self, bucket_dir: str, name: str, marker_suffix: str | None = None
    ) -> None:
        parts = name.split("/")
        if len(parts) > 3 or any(part in ("", ".", "..") for part in parts):
            raise OSError(f"{name!r} is not an entry path inside the bucket")
        target = os.path.join(bucket_dir, *parts)
        for level in range(1, len(parts) + 1):
            if os.path.islink(os.path.join(bucket_dir, *parts[:level])):
                raise OSError(f"{name!r} is or sits under a symlink")
        if not os.path.isdir(target):
            raise OSError(f"{name!r} is not a directory")
        if marker_suffix is not None:
            # The marker goes first: a marker beside a half-removed folder makes uv trust the half.
            marker = target + marker_suffix
            try:
                info = os.lstat(marker)
            except FileNotFoundError:
                info = None
            if info is not None:
                if not stat.S_ISREG(info.st_mode):
                    raise OSError(f"{marker!r} is not a regular file")
                os.unlink(marker)

        def make_writable(
            function: Callable[[str], object], path: str, _: BaseException
        ) -> None:
            # uv unpacks wheels and git checkouts read-only: lift the bits on the failing folder and its parent, retry once.
            for folder in (os.path.dirname(path), path):
                with contextlib.suppress(OSError):
                    if os.path.isdir(folder) and not os.path.islink(folder):
                        os.chmod(folder, 0o700)
            function(path)

        shutil.rmtree(target, onexc=make_writable)


class FilesystemLaneLiveness:
    """A lane is live when a run context holds a running pid, or a receipt is not final."""

    def live_lanes(
        self, run_roots: Sequence[str], receipt_roots: Sequence[str]
    ) -> set[str] | None:
        lanes: set[str] = set()
        for root in run_roots:
            path = Path(root)
            if not path.is_dir():
                continue
            try:
                entries = list(path.iterdir())
            except OSError:
                return None
            for entry in entries:
                name = entry.name
                if not name.startswith("rlane-"):
                    continue
                body = name[len("rlane-") :]
                if body.endswith(".ctx"):
                    body = body[:-4]
                if len(body) < 8 or body[-7] != "-":
                    continue
                if not all(c in "0123456789abcdef" for c in body[-6:]):
                    continue
                lane = body[:-7]
                pid_file = entry / "run.pid"
                if not pid_file.is_file():
                    continue
                try:
                    pid = int(pid_file.read_text(encoding="utf-8").strip())
                except (OSError, ValueError):
                    continue
                try:
                    os.kill(pid, 0)
                except PermissionError:
                    pass
                except OSError:
                    continue
                lanes.add(lane)
        for root in receipt_roots:
            path = Path(root)
            if not path.is_dir():
                continue
            try:
                entries = list(path.iterdir())
            except OSError:
                return None
            for entry in entries:
                if not entry.is_dir():
                    continue
                lane = entry.name
                try:
                    receipts = list(entry.glob("*.json"))
                except OSError:
                    return None
                for receipt in receipts:
                    try:
                        document = json.loads(receipt.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if isinstance(document, dict) and document.get("final") is False:
                        lanes.add(lane)
                        break
        return lanes


@dataclass(frozen=True)
class LaneLedgerState:
    """The newest CLAIM and the newest TERMINAL of one lane, in epoch seconds.

    ``None`` when the lane has no row of that kind in the window.
    """

    claim: float | None
    terminal: float | None


def fold_lane_states(lines: Iterable[str]) -> dict[str, LaneLedgerState]:
    """The newest CLAIM and TERMINAL of every lane the ledger rows name, sorted by lane.

    The ledger's own row grammar reads each row; only a CLAIM or TERMINAL row that names its lane in a
    ``lane=<token>`` cell and carries a zoned stamp dates a lane. Every lane with any CLAIM or
    TERMINAL row of the window appears, whether or not it is closed.
    """
    states: dict[str, LaneLedgerState] = {}
    for line in lines:
        row = parse_row(line, types=_DATED_ROW_TYPES)
        if row is None:
            continue
        lane = row.token("lane")
        if lane is None:
            continue
        try:
            stamp = datetime.fromisoformat(row.stamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        if stamp.tzinfo is None:
            continue
        current = states.get(lane)
        claim = None if current is None else current.claim
        terminal = None if current is None else current.terminal
        epoch = stamp.timestamp()
        if row.row_type == "CLAIM":
            claim = epoch if claim is None else max(claim, epoch)
        else:
            terminal = epoch if terminal is None else max(terminal, epoch)
        states[lane] = LaneLedgerState(claim=claim, terminal=terminal)
    return {lane: states[lane] for lane in sorted(states)}


class LoaderLaneClosure:
    """Run the ledger rows loader the overlay declares and fold the rows it prints.

    The loader is the one sanctioned ledger reader (it reads the bus-fed projection); this adapter opens
    no ledger file. Exit 0 (the node answered) and exit 10 (the loader's own counted file fallback
    answered) carry rows; any other exit, a timeout or a missing binary is an unreadable ledger.
    """

    def lane_states(
        self, loader: ModelLedgerLoader
    ) -> dict[str, LaneLedgerState] | None:
        argv = [
            *loader.argv,
            "--reader",
            loader.reader,
            "--window-hours",
            str(loader.window_hours),
        ]
        try:
            proc = _run(argv, timeout_s=loader.timeout_seconds)
        except OSError:
            return None
        if proc.returncode not in _LOADER_ANSWERED_EXITS:
            return None
        return fold_lane_states(proc.stdout.splitlines())


class FilesystemLaneReceipts:
    """Read the receipt files of one lane from the filesystem.

    A receipt whose JSON ``final`` is true says the run finished; ``final`` false counts toward
    ``not_final``. A parse error, a non-object body or a missing or non-bool ``final`` is unreadable,
    as is a matched path that is a symlink or not a regular file; nothing over 1 MiB is read.
    """

    _MAX_BYTES = 1 << 20

    def read(self, root: str, pattern: str) -> ReceiptReading:
        base = Path(os.path.expanduser(root))
        if not base.is_dir():
            return ReceiptReading(files=0, unreadable=0, not_final=0, newest_mtime=0.0)
        files = 0
        unreadable = 0
        not_final = 0
        newest = 0.0
        for match in base.glob(pattern):
            files += 1
            try:
                info = match.lstat()
            except OSError:
                unreadable += 1
                continue
            newest = max(newest, info.st_mtime)
            if (
                match.is_symlink()
                or not match.is_file()
                or info.st_size > self._MAX_BYTES
            ):
                unreadable += 1
                continue
            try:
                document = json.loads(match.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                unreadable += 1
                continue
            if not isinstance(document, dict) or not isinstance(
                document.get("final"), bool
            ):
                unreadable += 1
                continue
            if not document["final"]:
                not_final += 1
        return ReceiptReading(
            files=files, unreadable=unreadable, not_final=not_final, newest_mtime=newest
        )


class DockerContainerMounts:
    """Every bind-mount source of every running container, read with ``docker ps`` and ``docker inspect``."""

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s

    #: ``-q`` lists the running containers; ``-aq`` lists the stopped ones too.
    LIST_FLAGS = "-q"

    def mount_sources(self) -> set[str] | None:
        try:
            listing = _run(
                [*CONTAINER_LIST_ARGV, self.LIST_FLAGS], timeout_s=self.timeout_s
            )
        except OSError:
            return None
        if listing.returncode != 0:
            return None
        ids = listing.stdout.split()
        if not ids:
            return set()
        try:
            inspected = _run(
                [
                    *CONTAINER_INSPECT_ARGV,
                    "{{range .Mounts}}{{.Source}}{{println}}{{end}}",
                    *ids,
                ],
                timeout_s=self.timeout_s,
            )
        except OSError:
            return None
        if inspected.returncode != 0:
            return None
        return {line for line in inspected.stdout.splitlines() if line.startswith("/")}


#: A cgroup path that names a container: Docker, containerd and Kubernetes put their processes under one of these.
_CONTAINER_CGROUP = re.compile(r"docker|containerd|kubepods|libpod")


class DockerSupersededFolders(DockerContainerMounts):
    """Mounts of every container, the owner's host processes, and an emptying that runs as the owner."""

    LIST_FLAGS = "-aq"

    def __init__(self, timeout_s: float, proc_root: str = "/proc") -> None:
        super().__init__(timeout_s)
        self.proc_root = Path(proc_root)

    def unseen_holder(self, owner_uid: int) -> bool | None:
        if not (self.proc_root / "self").exists():
            return None
        for entry in self.proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat().st_uid != owner_uid:
                    continue
                cgroup = (entry / "cgroup").read_text(encoding="utf-8")
            except FileNotFoundError:
                continue  # gone since it was listed
            except OSError:
                return None
            if not _CONTAINER_CGROUP.search(cgroup):
                return True
        return False

    def empty_as(
        self, folder: str, uid: int, gid: int, image: str, timeout_s: float
    ) -> None:
        if uid == 0:
            raise OSError("a folder is never emptied as root")
        if "," in folder:
            raise OSError(f"{folder!r} holds a comma, which a docker mount cannot name")
        proc = _run(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--user",
                f"{uid}:{gid}",
                "--mount",
                f"type=bind,src={folder},dst=/superseded",
                "--entrypoint",
                "find",
                image,
                "/superseded",
                "-xdev",
                "-mindepth",
                "1",
                "-delete",
            ],
            timeout_s=timeout_s,
        )
        if proc.returncode != 0:
            raise OSError(proc.stderr[:200])


class FilesystemUnitFiles:
    """Unit files and their drop-ins, read as text; a declared directory that exists but cannot be read is unreadable."""

    SUFFIXES = (".service", ".timer", ".path", ".socket", ".mount", ".conf")

    def unit_texts(self, roots: Sequence[str]) -> list[str] | None:
        texts: list[str] = []
        for root in roots:
            base = Path(root)
            if not base.is_dir():
                continue
            try:
                for current, _dirs, files in os.walk(base, followlinks=False):
                    for name in files:
                        if name.endswith(self.SUFFIXES):
                            with contextlib.suppress(OSError, UnicodeError):
                                texts.append(
                                    (Path(current) / name).read_text(encoding="utf-8")
                                )
            except OSError:
                return None
        return texts


class ShutilDisk:
    """Disk usage via ``shutil.disk_usage``."""

    def reading(self, path: str) -> ModelDiskReading:
        usage = shutil.disk_usage(path)
        return ModelDiskReading(
            path=path,
            used_bytes=usage.used,
            total_bytes=usage.total,
            used_percent=100.0 * usage.used / usage.total if usage.total else 0.0,
            free_bytes=usage.free,
        )


class SqlitePreCommitStore:
    """The pre-commit store's sqlite index, taken under the ``.lock`` file beside it.

    The row for a hook repository folder goes before the folder does, so pre-commit never finds a
    row whose folder is gone.
    """

    def forget(
        self, index_db: str, repo_path: str
    ) -> Literal["forgotten", "unreferenced", "locked"]:
        if not os.path.exists(index_db):
            raise OSError("index_db absent")
        lock_path = os.path.join(os.path.dirname(index_db), ".lock")
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "locked"
            try:
                connection = sqlite3.connect(index_db, timeout=5)
                try:
                    cursor = connection.execute(
                        "DELETE FROM repos WHERE path = ?", (repo_path,)
                    )
                    connection.commit()
                    return "forgotten" if cursor.rowcount > 0 else "unreferenced"
                finally:
                    connection.close()
            except sqlite3.Error as exc:
                raise OSError(str(exc)[:200]) from exc
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
            os.close(descriptor)


class RetentionCleanupArchive:
    """Archive through ``node_retention_cleanup``'s own verified-copy code.

    The archive root is the directory the file-retention contract's ``archive_root_env`` names; a
    source is copied there as ``.gz`` or ``.tar.gz`` and read back by checksum before the pass may
    remove it, and ``synced`` reads the contract's ``synced_marker_xattr`` off the copy.
    """

    def root(self, host: str) -> Path | None:
        raw = os.environ.get(load_file_policy().archive_root_env)
        raw = stored_archive_root(host, load_file_policy()) or raw
        if not raw:
            return None
        path = Path(raw)
        return path if path.is_dir() else None

    def archive(self, source: Path, dest: Path) -> int:
        return _ensure_archive(source, dest)

    def verify(self, source: Path, dest: Path) -> None:
        _verify_archive(source, dest)

    def save_evidence(
        self, source: Path, dest_dir: Path, globs: Sequence[str], max_bytes: int
    ) -> int:
        return copy_evidence(source, dest_dir, globs, max_bytes)

    def archivable(self, source: Path) -> bool:
        """The archive code copies regular files and leaves out symlinks and its own protected names (.git, memory,
        the ledger); an entry holding any of them would lose them at removal, so it is not archivable. A lane's
        worktree holds a ``.git`` file that only points at the canonical clone's object store (``gitdir: <path>``):
        the commits live there, so leaving the pointer out loses nothing, and the entry is archivable (OMN-27964: every
        lane run folder holds one, so the pass kept all 4628 as not_archivable and freed nothing)."""
        if source.is_symlink() or _is_protected(source):
            return False
        if not source.is_dir():
            return True
        for current, dirs, files in os.walk(source, followlinks=False):
            for name in (*dirs, *files):
                path = os.path.join(current, name)
                if os.path.islink(path):
                    return False
                if _is_protected(Path(name)) and not _is_gitlink_file(Path(path)):
                    return False
        return True

    def synced(self, dest: Path) -> bool:
        marker = load_file_policy().synced_marker_xattr
        return not marker or _has_marker(dest, marker)


@dataclass(frozen=True)
class HostRetentionPorts:
    """The thirteen ports a handler needs, with a ``default()`` of the real adapters."""

    runner_state: CiHostStatePort
    runner_remove: CiHostRemovePort
    uv_cache: UvCachePort
    uv_archive: UvArchivePort
    lane_liveness: LaneLivenessPort
    container_mounts: ContainerMountPort
    unit_files: UnitFilesPort
    disk: DiskPort
    pre_commit_store: PreCommitStorePort
    lane_closure: LaneClosurePort = field(default_factory=LoaderLaneClosure)
    lane_receipts: LaneReceiptsPort = field(default_factory=FilesystemLaneReceipts)
    archive: ArchivePort = field(default_factory=RetentionCleanupArchive)
    superseded: SupersededFolderPort = field(
        default_factory=lambda: DockerSupersededFolders(120)
    )

    @classmethod
    def default(cls, docker_timeout_s: float) -> HostRetentionPorts:
        return cls(
            runner_state=DockerCiHostState(docker_timeout_s),
            runner_remove=DockerCiHostRemove(docker_timeout_s),
            uv_cache=ProcessUvCache(),
            uv_archive=FilesystemUvArchive(),
            lane_liveness=FilesystemLaneLiveness(),
            container_mounts=DockerContainerMounts(docker_timeout_s),
            unit_files=FilesystemUnitFiles(),
            disk=ShutilDisk(),
            pre_commit_store=SqlitePreCommitStore(),
            superseded=DockerSupersededFolders(docker_timeout_s),
        )
