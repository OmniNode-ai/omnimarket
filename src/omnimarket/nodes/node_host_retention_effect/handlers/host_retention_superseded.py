# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Folders of a superseded cache layout: a row names them, the pass lists them and removes what nothing mounts or holds.

A cache that moved leaves its old folders behind, and no age or size class reads them. A folder goes only when its row says
``remove``, no container (running or stopped) mounts it or a folder above or inside it, no live process and no unit file
names it, and no other filesystem, socket or pipe is inside it. A folder another user owns is emptied by a throwaway
container that runs as that owner, never as root, and only when the row names the image.

A row with ``move_to`` deletes nothing: under the same guards the folder is copied to that path and replaced by a symlink.
"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_pass import (
    _Pass,
    describe_error,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    SupersededFolderPort,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetention,
    ModelRetentionBounds,
    ModelRetentionItem,
    ModelSupersededCache,
)

SUPERSEDED = "superseded_cache"
# A declared folder sits at least this many components under /, so no row can name a top-level or second-level tree.
_MIN_DEPTH = 3


@dataclass(frozen=True)
class FolderChecks:
    """What the pass reads about one folder and how it removes it; the handler wires each one."""

    held: Callable[[Path], bool]  # a live process names it
    named_by_unit: Callable[[Path], bool]
    special: Callable[[Path], bool]  # a socket, pipe, device or other filesystem inside
    size: Callable[[Path], int]
    remove: Callable[[Path], None]
    held_now: Callable[[Path], bool]  # ``held``, from a fresh read of the processes


# Names beside the two ends of a move; a killed pass leaves at most these, and the next pass clears them.
_COPYING = ".moving"
_MOVED_ASIDE = ".moved-aside"


def superseded_folders(cache: ModelSupersededCache) -> list[str]:
    """The folders one row names: its path, or one per id when the path holds ``{id}``."""
    if not cache.ids:
        return [cache.path]
    return [cache.path.replace("{id}", i) for i in cache.ids]


def _used_paths(row: ModelHostRetention) -> list[str]:
    """Every path the row still uses; a superseded folder may not be one, hold one or sit inside one."""
    paths = [age.root for age in row.age_classes]
    for group in row.runner_groups:
        for mount in group.mounts:
            paths.extend(mount.host_root_template.format(id=i) for i in group.ids)
    paths.extend(cache.path for cache in row.uv_caches)
    paths.extend(row.lane_run_roots)
    paths.extend(row.receipt_roots)
    paths.extend(row.unit_roots)
    if row.cold_store is not None and row.cold_store.archive_target is not None:
        paths.append(row.cold_store.archive_target)
    return paths


def _overlaps(one: str, other: str) -> bool:
    return one == other or one.startswith(other + "/") or other.startswith(one + "/")


def superseded_refusals(
    row: ModelHostRetention, bounds: ModelRetentionBounds
) -> list[str]:
    """Every refusal text for the superseded cache rows of a host (empty when valid)."""
    refusals: list[str] = []
    allowed = bounds.root_leaf_names.get("superseded_cache", ())
    used = [os.path.realpath(path) for path in _used_paths(row)]
    for cache in row.superseded_caches:
        for path in superseded_folders(cache):
            declared = Path(path)
            what = f"superseded cache {cache.name}: folder {path!r}"
            refusals.extend(_target_refusals(cache, path, allowed, used))
            if not declared.is_absolute() or os.path.normpath(path) != path:
                refusals.append(f"{what} must be an absolute, normalised path")
            elif len(declared.parts) <= _MIN_DEPTH:
                refusals.append(f"{what} is too close to the filesystem root")
            elif declared.name not in allowed:
                refusals.append(
                    f"{what} is named {declared.name!r}; the contract allows only {', '.join(allowed)}"
                )
            elif _moved(cache, declared):
                continue  # an earlier pass moved it: the symlink is the finished state
            elif declared.is_symlink() or os.path.realpath(path) != path:
                refusals.append(f"{what} is a symlink or sits under one")
            elif any(_overlaps(path, live) for live in used):
                refusals.append(f"{what} overlaps a path the row still uses")
    return refusals


def _moved(cache: ModelSupersededCache, folder: Path) -> bool:
    """The folder is already the symlink to its row's ``move_to``."""
    return (
        cache.move_to is not None
        and folder.is_symlink()
        and os.readlink(folder) == cache.move_to
        and os.path.realpath(folder.parent) == str(folder.parent)
    )


def _target_refusals(
    cache: ModelSupersededCache,
    path: str,
    allowed: Collection[str],
    used: Collection[str],
) -> list[str]:
    """Every refusal text for a row's ``move_to`` (empty when it declares none or a valid one)."""
    target = cache.move_to
    if target is None:
        return []
    what = f"superseded cache {cache.name}: move_to {target!r}"
    if not Path(target).is_absolute() or os.path.normpath(target) != target:
        return [f"{what} must be an absolute, normalised path"]
    if len(Path(target).parts) <= _MIN_DEPTH:
        return [f"{what} is too close to the filesystem root"]
    if Path(target).name not in allowed:
        return [
            f"{what} is named {Path(target).name!r}; the contract allows only {', '.join(allowed)}"
        ]
    if os.path.realpath(target) != target:
        return [f"{what} is a symlink or sits under one"]
    if _overlaps(target, path) or any(_overlaps(target, live) for live in used):
        return [f"{what} overlaps the folder or a path the row still uses"]
    return []


def _move(
    folder: Path, target: Path, size: int, checks: FolderChecks, out: _Pass
) -> bool:
    """Copy ``folder`` to ``target`` and leave a symlink in its place; False when nothing was swapped.

    The old folder is dropped only after the whole copy is in place under its final name and the symlink points at it.
    """
    copying = target.with_name(target.name + _COPYING)
    aside = folder.with_name(folder.name + _MOVED_ASIDE)
    if shutil.disk_usage(target.parent).free < size:
        out.errors.append(f"{folder}: {target.parent} has less than {size} bytes free")
        return False
    if os.path.lexists(copying):
        checks.remove(copying)
    shutil.copytree(folder, copying, symlinks=True)
    copying.rename(target)  # over an empty folder or nothing, never a filled one
    if checks.held_now(folder):
        checks.remove(target)
        out.keep(SUPERSEDED, str(folder), "held_by_process")
        return False
    folder.rename(aside)
    try:
        folder.symlink_to(target)
    except OSError:
        aside.rename(folder)
        raise
    checks.remove(aside)
    return True


def _mounted(folder: str, sources: Collection[str]) -> bool:
    """A container mounts the folder, something inside it, or a folder above it (the filesystem root alone does not count)."""
    return any(
        source != "/" and _overlaps(folder, source.rstrip("/")) for source in sources
    )


def _mount_inside(folder: str, mountinfo: str = "/proc/self/mountinfo") -> bool:
    """The kernel holds a mount at the folder or under it; a removal would reach into what is mounted there."""
    try:
        lines = Path(mountinfo).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return os.path.ismount(folder)
    points = (line.split()[4].replace("\\040", " ") for line in lines)
    return any(point == folder or point.startswith(folder + "/") for point in points)


def _empty(folder: Path) -> bool:
    try:
        return not any(folder.iterdir())
    except OSError:
        return False


def _drop_empty(folder: Path) -> None:
    """Remove an emptied folder when its parent lets this user; an empty folder left under another user's parent is no failure."""
    if os.access(folder.parent, os.W_OK):
        folder.rmdir()


def _move_reason(target: Path, foreign: bool) -> str | None:
    """Why a folder cannot move to ``target`` (None when it can)."""
    if foreign:
        return "not_removable"
    if not target.parent.is_dir():
        return (
            "target_absent"  # the volume is not mounted, or its folder was never made
        )
    if os.path.lexists(target) and not (target.is_dir() and _empty(target)):
        return "target_exists"
    return None


def run_superseded(
    row: ModelHostRetention,
    *,
    uid: int,
    dry_run: bool,
    checks: FolderChecks | None,
    unread: tuple[str, ...],
    port: SupersededFolderPort,
    out: _Pass,
) -> None:
    """List every declared folder that exists; remove the ones whose row says so and nothing mounts or holds."""
    out.begin(SUPERSEDED)
    mounts = port.mount_sources()
    if mounts is None:
        unread = (*unread, "container mounts unreadable")
    if checks is None or mounts is None or unread:
        out.errors.extend(f"{SUPERSEDED}: {text}" for text in unread)
        return
    declared = [
        (cache, folder)
        for cache in row.superseded_caches
        for folder in superseded_folders(cache)
    ]
    for position, (cache, path) in enumerate(declared):
        if out.spent():
            out.errors.append(f"{SUPERSEDED}: time budget spent")
            out.budget_spent(SUPERSEDED, len(declared) - position)
            return
        folder = Path(path)
        if _moved(cache, folder):
            aside = folder.with_name(folder.name + _MOVED_ASIDE)
            if not dry_run and os.path.lexists(aside):
                try:
                    checks.remove(aside)
                except OSError as exc:
                    out.errors.append(f"{aside}: {describe_error(exc)}")
            out.keep(SUPERSEDED, path, "already_moved")
            continue
        try:
            info = folder.lstat()
        except FileNotFoundError:
            out.keep(SUPERSEDED, path, "already_gone")
            continue
        except OSError as exc:
            out.errors.append(f"{path}: {describe_error(exc)}")
            continue
        foreign = info.st_uid != uid
        reason = None
        if not stat.S_ISDIR(info.st_mode):
            reason = "protected"
        elif _empty(folder) and not os.access(folder.parent, os.W_OK):
            reason = "already_gone"
        elif _mounted(path, mounts):
            reason = "mounted_by_container"
        elif checks.held(folder):
            reason = "held_by_process"
        elif checks.named_by_unit(folder):
            reason = "referenced_by_unit"
        elif _mount_inside(path) or checks.special(folder):
            reason = "special_file"
        elif cache.move_to is not None:
            reason = _move_reason(Path(cache.move_to), foreign)
        elif foreign and cache.remove:
            if cache.remover_image is None or info.st_uid == 0:
                reason = "not_removable"
            # Another user's working directory and open files cannot be read, so a host process of the owner holds the folder.
            elif port.unseen_holder(info.st_uid) is not False:
                reason = "held_by_process"
        if reason is not None:
            out.keep(SUPERSEDED, path, reason)
            continue
        size = checks.size(folder)
        out.propose(
            ModelRetentionItem(
                class_name=SUPERSEDED,
                path=path,
                bytes=size,
                action="move"
                if cache.move_to is not None
                else "remove"
                if cache.remove
                else "list",
                reason=cache.name,
            )
        )
        if dry_run or (not cache.remove and cache.move_to is None):
            continue
        if cache.move_to is not None:
            try:
                if _move(folder, Path(cache.move_to), size, checks, out):
                    out.done(SUPERSEDED, size, path)
            except OSError as exc:  # shutil.Error is one
                out.errors.append(f"{path}: {describe_error(exc)}")
            continue
        try:
            if foreign:
                assert cache.remover_image is not None  # kept as not_removable above
                port.empty_as(
                    path,
                    info.st_uid,
                    info.st_gid,
                    cache.remover_image,
                    out.remaining(cache.remove_timeout_seconds),
                )
                if not _empty(folder):
                    out.errors.append(f"{path}: still holds files")
                    continue
                _drop_empty(folder)
            else:
                checks.remove(folder)
        except OSError as exc:
            # A folder whose parent belongs to another user is emptied but cannot itself be unlinked.
            if os.path.lexists(folder) and not _empty(folder):
                out.errors.append(f"{path}: {describe_error(exc)}")
                continue
        out.done(SUPERSEDED, size, path)
