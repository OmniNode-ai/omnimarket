# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Age out the entries directly under a host's declared temp directories, and bound its package stores.

The rule is the one the host applies to its run directories, applied to the entries those directories
skip: an entry that sits directly under a declared temp directory is removed when

* its owner is the user running the pass,
* a fresh process read before removal finds no working directory, command, environment or open file
  that holds it,
* nothing under it has a modification or change time inside the retention window,
* its own name is no declared lock name and it contains no kernel-locked inode (a lock name inside it is not a
  lock, OMN-26097), and
* it holds no socket, pipe or other filesystem, because a live daemon may be listening there,
* the declared keep list holds it neither by its name nor by a path inside it,
* its own name and every name inside it match no kept-name kind (database, dump or
  restore-like names) and hold no sensitive word, and
* no git repository inside it holds own work: uncommitted or untracked files, or a commit that is on no
  remote ref. A repository git cannot be asked about counts as holding work. The common Git store
  of a registered linked worktree also stays, even when the checkout is elsewhere. An alternate
  object store declared by a clone under any temp root keeps both the borrower and its source.

An entry the keep list or the git check holds is named apart in the report with its reason.
So is an entry holding a folder that may not be read; that folder does not stop the pass from
judging the other entries.

The filesystem enters the shorter retention window when either byte or inode use reaches the pressure mark.
A directory is removed whole and a symlink is removed itself, never its target. A package store is
emptied, oldest version directory first, only when its filesystem is past the pressure mark, it is
over its declared ceiling and no live process names it: the store's index refers to the files in
it, so a partial eviction would leave an index row without a file.

Retention requires a readable process and kernel lock table.
"""

from __future__ import annotations

import contextlib
import errno
import fnmatch
import os
import re
import shutil
import stat
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    NodeOverlayNotFoundError,
    OverlayStoreChoice,
    load_structured_overlay,
)
from omnimarket.models.overlay_documents.model_temp_retention_sensitive_names_overlay import (
    ModelTempRetentionSensitiveNamesOverlay,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention import (
    ModelEntryClass,
    ModelKeepList,
    ModelKeptEntry,
    ModelRetentionBounds,
    ModelRetentionPass,
    ModelRetentionSchedule,
    ModelStoreCeiling,
    ModelTempRetentionHost,
    ModelTempRetentionOverlay,
    ModelTempRoot,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention_request import (
    ModelTempRetentionRequest,
)

NODE_NAME = "node_temp_retention_effect"
NODE_DIR = Path(__file__).resolve().parents[1]
CONTRACT_PATH = NODE_DIR / "contract.yaml"
OVERLAY_ENV = "ONEX_TEMP_RETENTION_OVERLAY"
SENSITIVE_NAMES_OVERLAY_ID = "temp_retention_sensitive_names"
MIB = 1024 * 1024
LIST_CAP = 50
# A name inside a path, as a process names it: up to the next separator or quote. A colon, comma or
# semicolon is a legal character of a name, so the whole run is one name; the pieces either side of such
# a mark are held too, because the same text is also a path list.
NAME_AFTER_ROOT = r"/([^/\n\"']+)"
LIST_MARKS = re.compile(r"[:,;]")
# A command line that runs the tool owning a store: its processes may be writing the store.
PACKAGE_TOOL = {"pnpm": re.compile(r"(?<![\w.-])pnpm(?![\w-])")}


class RefusalError(Exception):
    """The overlay or contract declares something unsafe; nothing was read or removed."""


@dataclass(frozen=True)
class ProcessReferences:
    """What the live processes hold: their working directories, one text per process (command line,
    environment, working directory and open files) and each command line alone."""

    directories: list[Path] = field(default_factory=list)
    blobs: list[str] = field(default_factory=list, repr=False)
    commands: list[str] = field(default_factory=list, repr=False)
    unreadable: list[int] = field(
        default_factory=list
    )  # same-user processes that refused a read
    locks: frozenset[tuple[int, int]] = (
        frozenset()
    )  # (device, inode) of kernel-locked files


def read_process_references() -> ProcessReferences | None:
    """The working directory of every readable process and its command line, environment and fd links.

    None when the process or kernel lock table cannot be read. A process of another user that
    cannot be read contributes nothing, and the owner check keeps that user's entries out of reach.
    A process of the running user that refuses a read is listed in ``unreadable``: it may hold an
    entry the pass cannot see, so the pass reports the count (``unreadable_count``) with its result.
    """
    proc = Path("/proc")
    if not (proc / "self").is_dir():
        return None
    found = ProcessReferences()
    me = os.getuid()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            same_user = entry.stat().st_uid == me
        except OSError:
            continue  # gone since it was listed
        refused = False
        parts: list[str] = []
        for name in ("cmdline", "environ"):
            try:
                text = (
                    (entry / name)
                    .read_bytes()
                    .replace(b"\0", b"\n")
                    .decode(errors="replace")
                )
                parts.append(text)
                if name == "cmdline":
                    found.commands.append(text.replace("\n", " "))
            except PermissionError:
                refused = True
            except OSError:
                pass
        try:
            cwd = os.readlink(entry / "cwd")
            found.directories.append(Path(cwd))
            parts.append(cwd)
        except PermissionError:
            refused = True
        except OSError:
            pass
        try:
            for descriptor in (entry / "fd").iterdir():
                with contextlib.suppress(OSError):
                    parts.append(os.readlink(descriptor))
        except PermissionError:
            refused = True
        except OSError:
            pass
        if refused and same_user:
            found.unreadable.append(int(entry.name))
        found.blobs.append("\n".join(parts))
    try:
        lock_table = (proc / "locks").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    lock_set: set[tuple[int, int]] = set()
    for line in lock_table.splitlines():
        parts = line.split()
        if len(parts) < 7:
            continue
        try:
            major, minor, inode = parts[5].split(":")
            device = os.makedev(int(major, 16), int(minor, 16))
            lock_set.add((device, int(inode)))
        except (ValueError, OSError):
            continue
    return replace(found, locks=frozenset(lock_set))


def used_percent(path: Path) -> float:
    usage = shutil.disk_usage(path)
    bytes_percent = 100.0 * usage.used / usage.total if usage.total else 0.0
    with contextlib.suppress(OSError):
        statvfs = os.statvfs(path)
        if statvfs.f_files:
            inode_percent = (
                100.0 * (statvfs.f_files - statvfs.f_ffree) / statvfs.f_files
            )
            return max(bytes_percent, inode_percent)
    return bytes_percent


def load_contract(contract_path: Path = CONTRACT_PATH) -> dict[str, Any]:
    document = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise RefusalError(f"{contract_path}: the contract must be a mapping")
    return document


def load_bounds(contract_path: Path = CONTRACT_PATH) -> ModelRetentionBounds:
    return ModelRetentionBounds.model_validate(
        load_contract(contract_path)["retention_bounds"]
    )


def default_sensitive_words(contract_path: Path = CONTRACT_PATH) -> tuple[str, ...]:
    return ModelTempRetentionSensitiveNamesOverlay.model_validate(
        {
            "name_words": load_contract(contract_path)["sensitive_names"][
                "default_name_words"
            ]
        }
    ).name_words


def load_sensitive_words(
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice = DECLARED_STORE,
) -> tuple[str, ...]:
    try:
        return load_structured_overlay(
            SENSITIVE_NAMES_OVERLAY_ID,
            ModelTempRetentionSensitiveNamesOverlay,
            environ,
            store=store,
            declared_only=True,
        ).name_words
    except NodeOverlayNotFoundError:
        return default_sensitive_words()


def sensitive_name_word(name: str, words: tuple[str, ...]) -> str:
    folded = name.casefold()
    for word in words:
        if not word.strip():
            continue
        if word.casefold() in folded:
            return word
    return ""


@cache
def _kept_name_kinds() -> tuple[
    tuple[str, tuple[tuple[str, re.Pattern[str]], ...]], ...
]:
    """The contract's kinds of name that keep an entry. No settings record replaces them."""
    return tuple(
        (
            item["kind"],
            tuple(
                (pattern, re.compile(fnmatch.translate(pattern)))
                for pattern in item["patterns"]
            ),
        )
        for item in load_contract()["kept_name_kinds"]
    )


@cache
def _any_kept_name() -> re.Pattern[str]:
    """One match over every pattern, so a name no kind holds costs one regex and not one per pattern."""
    return re.compile(
        "|".join(
            regex.pattern for _, patterns in _kept_name_kinds() for _, regex in patterns
        )
    )


def held_name(name: str, words: tuple[str, ...]) -> tuple[int, str, str] | None:
    """``(rank, kind, matched)`` of the first kind or list word that ``name`` holds, or None."""
    folded = name.casefold()
    kinds = _kept_name_kinds()
    if _any_kept_name().match(folded):
        for rank, (kind, patterns) in enumerate(kinds):
            for pattern, regex in patterns:
                if regex.match(folded):
                    return rank, kind, pattern
    if word := sensitive_name_word(name, words):
        return len(kinds), "sensitive name", word
    return None


def load_schedule(contract_path: Path = CONTRACT_PATH) -> ModelRetentionSchedule:
    return ModelRetentionSchedule.model_validate(
        load_contract(contract_path)["schedule"]
    )


def load_overlay(overlay_file: str = "") -> ModelTempRetentionOverlay:
    """Read the deployment overlay: the pinned file, else the environment pin, else the overlay roots."""
    if overlay_file:
        try:
            document = yaml.safe_load(Path(overlay_file).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise RefusalError(
                f"overlay {overlay_file} is unreadable ({type(exc).__name__})"
            ) from None
        if not isinstance(document, dict):
            raise RefusalError(
                f"overlay {overlay_file} must be a mapping, so no other overlay source is tried"
            )
        return load_structured_overlay(
            NODE_NAME, ModelTempRetentionOverlay, explicit=document
        )
    return load_structured_overlay(
        NODE_NAME, ModelTempRetentionOverlay, file_env=OVERLAY_ENV
    )


def host_row(
    overlay: ModelTempRetentionOverlay, host_name: str
) -> ModelTempRetentionHost:
    names = [row.name for row in overlay.hosts]
    if len(set(names)) != len(names):
        raise RefusalError("a host is declared more than once in the overlay")
    for row in overlay.hosts:
        if row.name == host_name:
            return row
    raise RefusalError(
        f"{host_name}: not in the {NODE_NAME} overlay, so no retention is declared for it"
    )


# ---------------------------------------------------------------------------------------- reading


def _check_declared_path(
    path: str,
    leaf_names: tuple[str, ...],
    what: str,
    leaf_patterns: tuple[str, ...] = (),
) -> Path:
    declared = Path(path)
    if not declared.is_absolute() or os.path.normpath(path) != path or path == "/":
        raise RefusalError(f"{what} {path!r} must be an absolute, normalised path")
    if declared.name not in leaf_names and not any(
        fnmatch.fnmatchcase(declared.name, pattern) for pattern in leaf_patterns
    ):
        raise RefusalError(
            f"{what} {path!r} is named {declared.name!r}. The contract allows only "
            f"leaf names {leaf_names!r} or leaf patterns {leaf_patterns!r}"
        )
    if declared.is_symlink() or os.path.realpath(path) != path:
        raise RefusalError(f"{what} {path!r} is a symlink or sits under one")
    return declared


def validate_declarations(
    row: ModelTempRetentionHost, bounds: ModelRetentionBounds
) -> list[tuple[list[re.Pattern[str]], list[re.Pattern[str]]]]:
    """Refuse every unsafe declaration of a host row before anything is read or removed.

    Returns, for each temp directory in declaration order, its compiled protected-name and
    lock-name patterns.
    """
    patterns: list[tuple[list[re.Pattern[str]], list[re.Pattern[str]]]] = []
    for declared in row.temp_roots:
        _check_declared_path(
            declared.path,
            bounds.temp_root_leaf_names,
            "temp directory",
            bounds.temp_root_leaf_patterns,
        )
        compiled: list[re.Pattern[str]] = []
        for pattern in declared.protected_name_patterns:
            try:
                compiled.append(re.compile(pattern))
            except re.error as exc:
                raise RefusalError(
                    f"protected name pattern {pattern!r} does not compile ({exc})"
                ) from None
        lock_patterns: list[re.Pattern[str]] = []
        for pattern in declared.lock_name_patterns:
            try:
                lock_patterns.append(re.compile(pattern))
            except re.error as exc:
                raise RefusalError(
                    f"lock name pattern {pattern!r} does not compile ({exc})"
                ) from None
        patterns.append((compiled, lock_patterns))
    for ceiling in row.store_ceilings:
        _check_declared_path(
            ceiling.path, (bounds.store_leaf_names[ceiling.kind],), "package store"
        )
    return patterns


class ScanBudgetSpentError(OSError):
    """A tree walk stopped because the time it was allowed ran out; nothing under the tree was judged."""


def _check_deadline(deadline: Callable[[], bool] | None, path: object) -> None:
    if deadline is not None and deadline():
        raise ScanBudgetSpentError(errno.ETIMEDOUT, "time budget spent", str(path))


@dataclass
class _Scan:
    newest: float
    special: bool
    locked: bool = False
    kept_path: str = ""
    repositories: list[Path] = field(default_factory=list)
    object_dirs: set[Path] = field(default_factory=set)
    worktree_registry: Path | None = None
    unreadable_folder: Path | None = None
    sensitive: str = ""
    category: str = ""


def _scan(
    path: Path,
    root_device: int,
    stop_after: float,
    locks: frozenset[tuple[int, int]] = frozenset(),
    lock_patterns: tuple[re.Pattern[str], ...] = (),
    spent: Callable[[], bool] | None = None,
    keep_paths: tuple[str, ...] = (),
    sensitive_words: tuple[str, ...] = (),
) -> _Scan:
    """The newest of the times that apply anywhere under ``path`` (symlinks not followed), read until it
    passes ``stop_after``; ``special`` when a socket, pipe, device or other filesystem is inside;
    ``locked`` when any inode under it holds a kernel lock, or when the entry's own name matches a lock pattern.

    A lock name is matched on the entry itself only, never on a file inside it (OMN-26097): a repository copy left in
    an ended lane's temp folder holds a ``uv.lock`` that is no lock, and matching it kept every such folder forever.
    A file inside that a live process holds is still found through the kernel lock table."""
    try:
        info = path.lstat()
    except OSError:
        return _Scan(newest=float("inf"), special=False)
    newest = max(info.st_mtime, info.st_ctime)
    special = info.st_dev != root_device or _is_special(info.st_mode)
    locked = (info.st_dev, info.st_ino) in locks or any(
        p.fullmatch(path.name) for p in lock_patterns
    )
    kept_path = keep_path_reason((path.name,), keep_paths)
    best: tuple[int, str, str, str] | None = None
    if hit := held_name(path.name, sensitive_words):
        best = (*hit, "own name")
    sensitive = f"{best[1]}: {best[2]} ({best[3]})" if best else ""
    category = best[1] if best else ""
    repositories: list[Path] = []
    object_dirs: set[Path] = set()
    worktree_registries: set[Path] = set()
    unreadable_folder: Path | None = None
    stack: list[tuple[Path, tuple[str, ...]]] = (
        [(path, (path.name,))] if stat.S_ISDIR(info.st_mode) else []
    )
    while stack and newest < stop_after:
        directory, parts = stack.pop()
        _check_deadline(spent, directory)
        names: set[str] = set()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    names.add(entry.name)
                    if (hit := held_name(entry.name, sensitive_words)) and (
                        best is None or hit[0] < best[0]
                    ):
                        best = (*hit, "a name inside")
                        sensitive = f"{best[1]}: {best[2]} ({best[3]})"
                        category = best[1]
                    kept_path = kept_path or keep_path_reason(
                        (*parts, entry.name), keep_paths
                    )
                    try:
                        child = entry.stat(follow_symlinks=False)
                    except OSError:
                        unreadable_folder = directory
                        newest = float(
                            "inf"
                        )  # an unreadable child counts as just touched
                        continue
                    newest = max(newest, child.st_mtime, child.st_ctime)
                    if child.st_dev != root_device or _is_special(child.st_mode):
                        special = True
                    if (child.st_dev, child.st_ino) in locks:
                        locked = True
                    if stat.S_ISDIR(child.st_mode):
                        stack.append((Path(entry.path), (*parts, entry.name)))
        except OSError:
            unreadable_folder = directory
            newest = float("inf")
            continue
        # A work tree holds ``.git``; a bare repository holds the three git names itself.
        git_store = {"HEAD", "objects", "refs"} <= names
        if ".git" in names or (".git" not in parts and git_store):
            repositories.append(directory)
        if git_store:
            object_dirs.add(directory / "objects")
        # Visit the store before its children. Only a real, empty directory
        # clears the hold. Never follow a link or open the checkout it names.
        if git_store and "worktrees" in names:
            worktree_registries.add(directory / "worktrees")
        if not names:
            worktree_registries.discard(directory)
    return _Scan(
        newest=newest,
        special=special,
        locked=locked,
        kept_path=kept_path,
        repositories=repositories,
        object_dirs=object_dirs,
        worktree_registry=min(worktree_registries, default=None),
        unreadable_folder=unreadable_folder,
        sensitive=sensitive,
        category=category,
    )


def _is_special(mode: int) -> bool:
    return (
        stat.S_ISSOCK(mode)
        or stat.S_ISFIFO(mode)
        or stat.S_ISBLK(mode)
        or stat.S_ISCHR(mode)
    )


def tree_bytes(path: Path, spent: Callable[[], bool] | None = None) -> int:
    """Allocated bytes under ``path``, each inode once, symlinks not followed (as ``du -s``).

    Only an inode with more than one link is remembered, so a tree of millions of files holds no per-file set.
    ``spent`` is asked once per folder; true raises ``ScanBudgetSpentError``.
    """
    seen: set[tuple[int, int]] = set()
    total = 0
    try:
        info = path.lstat()
    except OSError:
        return 0
    total += info.st_blocks * 512
    seen.add((info.st_dev, info.st_ino))
    stack = [str(path)] if stat.S_ISDIR(info.st_mode) else []
    while stack:
        directory = stack.pop()
        _check_deadline(spent, directory)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        child = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if child.st_nlink > 1 and not stat.S_ISDIR(child.st_mode):
                        key = (child.st_dev, child.st_ino)
                        if key in seen:
                            continue
                        seen.add(key)
                    total += child.st_blocks * 512
                    if stat.S_ISDIR(child.st_mode):
                        stack.append(entry.path)
        except OSError:
            continue
    return total


def _held_names(root: Path, refs: ProcessReferences) -> set[str]:
    """The first path component under ``root`` that any live process names."""
    names: set[str] = set()
    # A working directory is named by its real path, so a symlinked root is compared both ways (OMN-28934).
    for spelled in {root, root.resolve()}:
        for directory in refs.directories:
            with contextlib.suppress(ValueError):
                relative = directory.relative_to(spelled)
                if relative.parts:
                    names.add(relative.parts[0])
        pattern = re.compile(re.escape(str(spelled)) + NAME_AFTER_ROOT)
        for blob in refs.blobs:
            for token in pattern.findall(blob):
                for candidate in (token, *LIST_MARKS.split(token)):
                    names.add(candidate)
                    names.add(candidate.split()[0] if candidate.split() else candidate)
    return names


def _make_owned_directories_writable(path: Path, uid: int) -> None:
    """Give the owner full access to every directory under ``path`` that ``uid`` owns.

    A tree a test left with a read-only directory cannot be emptied: the files inside it cannot be
    unlinked, and ``rmtree`` stops with ``PermissionError``. Only directories owned by the running
    user are changed, symlinks are never followed, and only the owner bits are added.
    """
    stack = [path]
    while stack:
        directory = stack.pop()
        try:
            # Open the directory itself (never a symlink) and change the inode that was checked.
            # O_PATH exists on Linux only (this path also uses /proc); mypy on macOS lacks it.
            flags = (
                getattr(os, "O_PATH", 0) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            )
            descriptor = os.open(directory, flags)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid:
                    continue
                wanted = stat.S_IMODE(info.st_mode) | stat.S_IRWXU
                if wanted != stat.S_IMODE(info.st_mode):
                    os.chmod(f"/proc/self/fd/{descriptor}", wanted)
            finally:
                os.close(descriptor)
            stack.extend(
                Path(entry.path)
                for entry in os.scandir(directory)
                if entry.is_dir(follow_symlinks=False)
            )
        except OSError:
            continue


def _remove(path: Path, uid: int) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return
    try:
        shutil.rmtree(path)
    except PermissionError:
        _make_owned_directories_writable(path, uid)
        shutil.rmtree(path)


def _holds_foreign(path: Path, uid: int) -> bool:
    """True when something under ``path`` belongs to another user, so this one cannot empty it."""
    return any(
        os.lstat(os.path.join(folder, name)).st_uid != uid
        for folder, folders, files in os.walk(path)
        for name in (*folders, *files)
    )


# ------------------------------------------------------------------------------------------- git


def _alternate_sources(objects: Path, spent: Callable[[], bool] | None) -> set[Path]:
    """Read only a regular alternates file, preserving spaces and filesystem bytes."""
    marker = objects / "info" / "alternates"
    if objects.is_symlink() or marker.parent.is_symlink():
        raise ValueError("redirected Git object metadata")
    try:
        mode = marker.lstat().st_mode
    except FileNotFoundError:
        return set()
    if not stat.S_ISREG(mode):
        raise ValueError("irregular Git alternates file")

    sources: set[Path] = set()
    fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as lines:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Git alternates file changed while opening")
        limit = os.fpathconf(fd, "PC_PATH_MAX")
        if limit <= 0:
            raise ValueError("unknown filesystem path bound")
        while line := lines.readline(limit + 1):
            _check_deadline(spent, marker)
            if len(line) > limit or line.startswith(b'"'):
                # Never compare a truncated or Git-quoted path as a literal.
                raise ValueError("cannot resolve Git alternate")
            name = os.fsdecode(line.removesuffix(b"\n"))
            if name and not name.startswith("#"):
                # Relative names start at the object directory, one level above info.
                sources.add((objects / name).resolve())
    return sources


def _shared_object_dirs(
    roots: tuple[ModelTempRoot, ...], spent: Callable[[], bool] | None
) -> set[Path] | None:
    """Find both ends of Git alternates, or return None if the inventory is incomplete.

    Only the borrower records the relationship. Include young, busy and protected
    borrowers in every declared root, independently of removal order. A folder below a
    root that may not be read is passed over: the pass keeps and names its entry, and
    the inventory goes on for the rest. Every other read error leaves it incomplete.
    """
    shared: set[Path] = set()

    try:
        paths = {Path(root.path) for root in roots}
        for root in paths:
            # Some declared roots are children of other roots in the same pass.
            if any(parent in paths for parent in root.parents):
                continue
            try:
                mode = root.lstat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(mode) or root.resolve() != root:
                return None

            def unreadable(error: OSError, top: str = str(root)) -> None:
                if not isinstance(error, PermissionError) or error.filename == top:
                    raise error

            for directory, dirs, files in os.walk(root, onerror=unreadable):
                _check_deadline(spent, directory)
                if "HEAD" not in files or "objects" not in dirs or "refs" not in dirs:
                    continue
                # Submodules have their own stores. Skip only the bulk object data.
                dirs.remove("objects")
                objects = Path(directory) / "objects"
                try:
                    sources = _alternate_sources(objects, spent)
                except PermissionError:
                    # An unreadable folder stays with its entry; an unreadable file does not.
                    if os.access(objects / "info", os.R_OK | os.X_OK):
                        raise
                    continue
                if sources:
                    shared.add(objects)
                    shared.update(sources)
    except ScanBudgetSpentError:
        raise
    except (OSError, RuntimeError, ValueError):
        return None
    return shared


def _git(repository: Path, timeout: float, *args: str) -> str:
    """Ask git about one repository without writing to it.

    No inherited git location variable points git elsewhere, no index refresh changes a time the age rule
    reads, no repository hook or file-system monitor runs, and discovery never climbs above the folder.
    """
    env = scrub_git_location_env()
    env.update(
        GIT_OPTIONAL_LOCKS="0",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_CEILING_DIRECTORIES=str(repository.parent),
    )
    return subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.excludesFile=/dev/null",
            *args,
        ],
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
        timeout=timeout,
    ).stdout.strip()


def read_git_work(
    repository: Path, entry: Path, timeout: float
) -> tuple[bool, int, int, int]:
    """``(readable, changed, untracked, unpushed)`` of one repository found under ``entry``.

    Every ref counts when the git directory goes away with the entry; otherwise (a linked work tree of a
    clone that stays) only the commits of its own ``HEAD`` do.
    """
    try:
        common = Path(
            _git(
                repository,
                timeout,
                "rev-parse",
                "--path-format=absolute",
                "--git-common-dir",
            )
        ).resolve()
        changed = untracked = 0
        if _git(repository, timeout, "rev-parse", "--is-bare-repository") != "true":
            lines = _git(
                repository,
                timeout,
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignore-submodules=none",
            ).splitlines()
            untracked = sum(1 for line in lines if line.startswith("??"))
            changed = len(lines) - untracked
        revisions: list[str] = []
        if common.is_relative_to(entry.resolve()):
            revisions.append("--all")
        with contextlib.suppress(subprocess.CalledProcessError):
            _git(repository, timeout, "rev-parse", "--verify", "--quiet", "HEAD")
            revisions.append("HEAD")
        unpushed = (
            int(
                _git(
                    repository,
                    timeout,
                    "rev-list",
                    "--count",
                    *revisions,
                    "--not",
                    "--remotes",
                )
            )
            if revisions
            else 0
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, 0, 0, 0
    return True, changed, untracked, unpushed


# ------------------------------------------------------------------------------------------ passes


def _name_kept(
    out: dict[str, Any], category: str, path: Path | None = None, reason: str = ""
) -> None:
    """Count one kept entry under its category; an entry the keep list or git holds is also named."""
    out["kept"] += 1
    out["reasons"][category] = out["reasons"].get(category, 0) + 1
    if path is not None:
        out["named"].append(
            ModelKeptEntry(path=str(path), reason=reason, mib=tree_bytes(path) // MIB)
        )


def _pass_root(
    declared: ModelTempRoot,
    protected: list[re.Pattern[str]],
    lock_patterns: tuple[re.Pattern[str], ...],
    row: ModelTempRetentionHost,
    bounds: ModelRetentionBounds,
    *,
    now: float,
    uid: int,
    dry_run: bool,
    refs: ProcessReferences,
    used: Callable[[Path], float],
    deadline: float | None,
    clock: Callable[[], float],
    out: dict[str, Any],
    refresh: Callable[[], ProcessReferences | None],
    keep: ModelKeepList,
    shared_objects: Callable[[], set[Path] | None],
    sensitive_words: tuple[str, ...] = (),
) -> None:
    root = _check_declared_path(
        declared.path,
        bounds.temp_root_leaf_names,
        "temp directory",
        bounds.temp_root_leaf_patterns,
    )
    if not root.is_dir():
        out["refused"].append(f"{root}: not a directory, so nothing was read")
        return
    pressed = used(root) >= row.windows.pressure_percent
    hours = row.windows.pressure_retain_hours if pressed else row.windows.retain_hours
    out["windows"][str(root)] = hours
    cutoff = now - hours * 3600
    held = _held_names(root, refs)
    device = root.lstat().st_dev
    locks = refs.locks
    entries = sorted(root.iterdir(), key=lambda item: item.name)
    for index, entry in enumerate(entries):
        if deadline is not None and clock() >= deadline:
            out["deferred"] += len(entries) - index
            out["budget_exhausted"] = True
            break
        try:
            info = entry.lstat()
        except OSError:
            continue
        if info.st_uid != uid:
            if stat.S_ISDIR(info.st_mode) and not os.access(entry, os.R_OK | os.X_OK):
                _name_kept(out, "owned by another user", entry, "unreadable folder")
            else:
                _name_kept(out, "owned by another user")
            continue
        if any(p.fullmatch(entry.name) for p in protected):
            _name_kept(out, "protected name")
            continue
        if entry.name in held:
            out["busy"].append(str(entry))
            continue
        word = keep_word_reason(entry.name, keep.name_words)
        if word:
            _name_kept(out, "keep list", entry, word)
            continue
        scan = _scan(
            entry,
            device,
            cutoff,
            locks,
            lock_patterns,
            keep_paths=keep.paths,
            sensitive_words=sensitive_words,
        )
        if scan.special:
            _name_kept(out, "socket, pipe or other filesystem inside")
            continue
        if scan.locked:
            _name_kept(out, "locked")
            continue
        if scan.unreadable_folder is not None:
            where = scan.unreadable_folder.relative_to(entry.parent)
            _name_kept(
                out, "unreadable folder", entry, f"unreadable folder (in {where})"
            )
            continue
        if scan.newest >= cutoff:
            _name_kept(out, "inside the age window")
            continue
        if scan.kept_path:
            _name_kept(out, "keep list", entry, scan.kept_path)
            continue
        if scan.sensitive:
            _name_kept(out, scan.category, entry, scan.sensitive)
            continue
        try:
            work = HandlerTempRetention.git_keep_reason(
                entry, scan, bounds.git_timeout_seconds, shared_objects
            )
        except ScanBudgetSpentError:
            out["deferred"] += len(entries) - index
            out["budget_exhausted"] = True
            break
        if work:
            _name_kept(out, "git work", entry, work)
            continue
        size = tree_bytes(entry)
        if not dry_run:
            # A process can open or lock an entry during the initial scan.
            fresh = refresh()
            if fresh is None:
                out["errors"].append(
                    f"{root}: process references unreadable; skipped remaining entries"
                )
                return
            out["unreadable"] = max(out["unreadable"], len(fresh.unreadable))
            held = _held_names(root, fresh)
            locks = fresh.locks
            if entry.name in held:
                out["busy"].append(str(entry))
                continue
            if scan.object_dirs:
                # A new borrower can leave the source tree completely unchanged.
                try:
                    shared = _shared_object_dirs(
                        row.temp_roots,
                        lambda: deadline is not None and clock() >= deadline,
                    )
                except ScanBudgetSpentError:
                    out["deferred"] += len(entries) - index
                    out["budget_exhausted"] = True
                    break
                if shared is None or shared & scan.object_dirs:
                    _name_kept(out, "changed before removal")
                    continue
            rescan = _scan(
                entry,
                device,
                cutoff,
                locks,
                lock_patterns,
                keep_paths=keep.paths,
                sensitive_words=sensitive_words,
            )
            if (
                rescan.special
                or rescan.newest >= cutoff
                or rescan.locked
                or rescan.kept_path
                or rescan.sensitive
                or rescan.worktree_registry is not None
                or rescan.object_dirs != scan.object_dirs
            ):
                _name_kept(out, "changed before removal")
                continue
            try:
                _remove(entry, uid)
            except OSError as exc:
                if isinstance(exc, PermissionError) and _holds_foreign(entry, uid):
                    # A test ran a tool as root and left its files here. They are not this user's to remove (OMN-28189).
                    _name_kept(out, "holds files of another user")
                    continue
                out["errors"].append(f"{entry}: {type(exc).__name__}"[:300])
                if os.path.lexists(entry):
                    continue
        out["removed"].append(str(entry))
        out["freed"] += size
        group = out["classes"].setdefault(name_class(entry.name), [0, 0])
        group[0] += 1
        group[1] += size


def _pass_store(
    ceiling: ModelStoreCeiling,
    row: ModelTempRetentionHost,
    bounds: ModelRetentionBounds,
    *,
    uid: int,
    dry_run: bool,
    refs: ProcessReferences,
    used: Callable[[Path], float],
    out: dict[str, Any],
) -> None:
    store = _check_declared_path(
        ceiling.path, (bounds.store_leaf_names[ceiling.kind],), "package store"
    )
    if not store.is_dir():
        return
    if used(store) < row.windows.pressure_percent:
        return
    before = tree_bytes(store)
    limit = ceiling.ceiling_mib * MIB
    if before <= limit:
        return
    if store.name in _held_names(store.parent, refs) or any(
        PACKAGE_TOOL[ceiling.kind].search(command) for command in refs.commands
    ):
        out["stores"].append(
            f"{store}: held by a live {ceiling.kind} process, kept at "
            f"{before // MIB} MiB of {ceiling.ceiling_mib}"
        )
        return
    versions = sorted(
        (item for item in store.iterdir() if item.is_dir() and not item.is_symlink()),
        key=lambda item: item.lstat().st_mtime,
    )
    remaining = before
    removed = 0
    for version in versions:
        if remaining <= limit:
            break
        size = tree_bytes(version)
        if not dry_run:
            try:
                _remove(version, uid)
            except OSError as exc:
                out["errors"].append(f"{version}: {type(exc).__name__}"[:300])
            if os.path.lexists(version):
                # A failed deletion frees only what it did remove, and is not counted as removed.
                remaining -= max(size - tree_bytes(version), 0)
                continue
        remaining -= size
        removed += 1
    out["freed"] += before - remaining
    out["stores"].append(
        f"{store}: {'would remove' if dry_run else 'removed'} {removed} version directories, "
        f"{(before - remaining) // MIB} MiB freed, now {remaining // MIB} MiB of {ceiling.ceiling_mib}"
    )


def run_pass(
    row: ModelTempRetentionHost,
    bounds: ModelRetentionBounds,
    *,
    now: float,
    uid: int,
    dry_run: bool = False,
    references: Callable[[], ProcessReferences | None] = read_process_references,
    used_percent: Callable[[Path], float] = used_percent,
    list_cap: int = LIST_CAP,
    budget_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    keep: ModelKeepList | None = None,
    sensitive_words: tuple[str, ...] | None = None,
) -> ModelRetentionPass:
    """One pass over one host's declared temp directories and stores."""
    deadline = clock() + budget_seconds if budget_seconds is not None else None
    out: dict[str, Any] = {
        "removed": [],
        "busy": [],
        "refused": [],
        "errors": [],
        "stores": [],
        "windows": {},
        "kept": 0,
        "deferred": 0,
        "budget_exhausted": False,
        "freed": 0,
        "unreadable": 0,
        "reasons": {},
        "named": [],
        "classes": {},
    }
    keep = keep or ModelKeepList()
    if sensitive_words is None:
        sensitive_words = default_sensitive_words()
    # Every declaration is checked before the first removal, so a refusal never follows a removal.
    protected = validate_declarations(row, bounds)

    @cache
    def shared_objects() -> set[Path] | None:
        return _shared_object_dirs(
            row.temp_roots, lambda: deadline is not None and clock() >= deadline
        )

    # The references are read again before each directory and store: a process that starts during a
    # long scan of an earlier one is seen by the next.
    roots = list(zip(row.temp_roots, protected, strict=True))
    for index in range(len(roots) + len(row.store_ceilings)):
        # The first root checks the deadline before its first entry. Check it here before
        # preparing any subsequent root or store, even if the previous root finished.
        if out["budget_exhausted"] or (
            index > 0 and deadline is not None and clock() >= deadline
        ):
            out["budget_exhausted"] = True
            if index < len(roots):
                declared, _ = roots[index]
                # Count names without inspecting any of the entries in this root.
                with contextlib.suppress(OSError), os.scandir(declared.path) as entries:
                    out["deferred"] += sum(1 for _ in entries)
            else:
                ceiling = row.store_ceilings[index - len(roots)]
                out["stores"].append(f"{ceiling.path}: skipped, the pass budget ended")
            continue
        refs = references()
        if refs is None:
            out["errors"].append("process references unreadable; retention stopped")
            break
        out["unreadable"] = max(out["unreadable"], len(refs.unreadable))
        if index < len(roots):
            declared, (patterns, lock_patterns) = roots[index]
            _pass_root(
                declared,
                patterns,
                tuple(lock_patterns),
                row,
                bounds,
                now=now,
                uid=uid,
                dry_run=dry_run,
                refs=refs,
                used=used_percent,
                deadline=deadline,
                clock=clock,
                out=out,
                refresh=references,
                keep=keep,
                shared_objects=shared_objects,
                sensitive_words=sensitive_words,
            )
        else:
            _pass_store(
                row.store_ceilings[index - len(roots)],
                row,
                bounds,
                uid=uid,
                dry_run=dry_run,
                refs=refs,
                used=used_percent,
                out=out,
            )
    return ModelRetentionPass(
        host=row.name,
        dry_run=dry_run,
        removed=tuple(out["removed"][:list_cap]),
        removed_count=len(out["removed"]),
        freed_mib=out["freed"] // MIB,
        busy=tuple(out["busy"][:list_cap]),
        busy_count=len(out["busy"]),
        kept_count=out["kept"],
        deferred_count=out["deferred"],
        budget_exhausted=out["budget_exhausted"],
        unreadable_count=out["unreadable"],
        refused=tuple(out["refused"]),
        windows=out["windows"],
        stores=tuple(out["stores"]),
        errors=tuple(out["errors"]),
        kept_reasons=out["reasons"],
        kept_named=tuple(out["named"][:list_cap]),
        kept_named_count=len(out["named"]),
        largest_classes=tuple(
            ModelEntryClass(name=name, count=count, mib=total // MIB)
            for name, (count, total) in sorted(
                out["classes"].items(), key=lambda item: (-item[1][1], item[0])
            )[: bounds.report_class_count]
        ),
    )


def keep_word_reason(name: str, words: tuple[str, ...]) -> str:
    """Why the keep list holds a temp entry by its name, or "".

    ``words`` are the keep-list words. When ``name`` contains one of them as a substring, return
    "keep list word: <word>" for the first word of ``words``, in their order, that ``name`` contains.
    Otherwise return "". A blank word never matches.
    """
    for word in words:
        if not word.strip():
            continue
        if word in name:
            return f"keep list word: {word}"
    return ""


def keep_path_reason(parts: tuple[str, ...], patterns: tuple[str, ...]) -> str:
    """Why the keep list holds a temp entry by a path found in it, or "".

    ``parts`` are the components of one path, from the temp entry itself downwards. Each pattern of
    ``patterns`` is one or more components joined by "/", and each component is a case-sensitive
    fnmatch pattern. A pattern of N components matches when the last N components of ``parts`` match
    it component by component. A path with fewer components than the pattern does not match it.
    Return "keep list path: <pattern>" for the first matching pattern in the order of ``patterns``,
    else "". The module ``fnmatch`` is already imported.
    """
    for pattern in patterns:
        components = pattern.split("/")
        if len(components) > len(parts):
            continue
        if all(
            fnmatch.fnmatchcase(part, component)
            for part, component in zip(
                parts[-len(components) :], components, strict=True
            )
        ):
            return f"keep list path: {pattern}"
    return ""


def git_work_reason(readable: bool, changed: int, untracked: int, unpushed: int) -> str:
    """Why a temp entry holding a git repository is never removed, or "" when it holds no own work.

    ``readable`` is False when git could not be asked: return "git work unreadable". Otherwise
    ``changed`` counts tracked files with uncommitted changes, ``untracked`` counts untracked files
    and ``unpushed`` counts commits that are on no remote ref. Return "" when all three are 0.
    Otherwise return "git work: " followed by the non-zero parts, in this order, joined by ", ":
    "<n> uncommitted", "<n> untracked", "<n> unpushed".
    """
    if not readable:
        return "git work unreadable"
    parts = []
    if changed:
        parts.append(f"{changed} uncommitted")
    if untracked:
        parts.append(f"{untracked} untracked")
    if unpushed:
        parts.append(f"{unpushed} unpushed")
    if not parts:
        return ""
    return "git work: " + ", ".join(parts)


def name_class(name: str) -> str:
    """The class of a temp entry's name, used to group a dry list.

    Split ``name`` into pieces at each "-", "_" and ".", ignoring empty pieces. When the first piece
    is made only of lowercase ASCII letters, take the leading run of such pieces, at most three, and
    join them with "-"; append "*" when any piece is left over. Otherwise take the first piece with
    every run of digits replaced by "N", and append "*" when any piece is left over. A name with no
    piece is returned unchanged. The module ``re`` is already imported.
    """
    pieces = [piece for piece in re.split(r"[-_.]", name) if piece]
    if not pieces:
        return name
    if re.fullmatch(r"[a-z]+", pieces[0]):
        taken: list[str] = []
        for piece in pieces:
            if len(taken) >= 3 or not re.fullmatch(r"[a-z]+", piece):
                break
            taken.append(piece)
        result = "-".join(taken)
        if len(taken) < len(pieces):
            result += "*"
        return result
    result = re.sub(r"\d+", "N", pieces[0])
    if len(pieces) > 1:
        result += "*"
    return result


class HandlerTempRetention:
    """``handle(request) -> result``: read the overlay row of the host and run one pass."""

    def __init__(
        self,
        *,
        now: Callable[[], float] | None = None,
        references: Callable[[], ProcessReferences | None] = read_process_references,
    ) -> None:
        self.now = now or time.time
        self.references = references

    @staticmethod
    def git_keep_reason(
        entry: Path,
        scan: _Scan,
        timeout: float,
        shared_objects: Callable[[], set[Path] | None],
    ) -> str:
        """Keep a shared Git store or the first repository with local work."""
        if scan.worktree_registry is not None:
            where = scan.worktree_registry.relative_to(entry.parent)
            return f"git work: linked worktree metadata (in {where})"
        if scan.object_dirs:
            shared = shared_objects()
            if shared is None:
                return "git work unreadable: shared object stores"
            if matches := shared & scan.object_dirs:
                where = min(matches).relative_to(entry.parent)
                return f"git work: shared object store (in {where})"
        for repository in sorted(scan.repositories):
            reason = git_work_reason(*read_git_work(repository, entry, timeout))
            if reason:
                where = repository.relative_to(entry.parent)
                return f"{reason} (in {where})"
        return ""

    def handle(self, request: ModelTempRetentionRequest) -> ModelRetentionPass:
        overlay = load_overlay(request.overlay_file)
        row = host_row(overlay, request.host_name)
        return run_pass(
            row,
            load_bounds(),
            now=self.now(),
            uid=os.getuid(),
            dry_run=request.dry_run,
            references=self.references,
            budget_seconds=request.budget_seconds,
            keep=overlay.keep,
            sensitive_words=load_sensitive_words(),
        )
