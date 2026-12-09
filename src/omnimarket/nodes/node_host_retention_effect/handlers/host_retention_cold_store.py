# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cold store class: move files older than a bound to an external volume, verified, then delete the source.

One file goes through four steps in this order and no other: copy to the target, read the copy back and compare its
sha256 with the source's, append one manifest line (source path, size, sha256, ``archived_at``), delete the source.
A step that fails stops that file, so a failed verify deletes nothing. A target that is unset or not an existing folder
is a dry run: every source reports the count and bytes it would move and nothing is written or removed.
"""

from __future__ import annotations

import fnmatch
import glob
import hashlib
import json
import os
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_pass import (
    _Pass,
    describe_error,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelColdStore,
    ModelColdStoreBound,
    ModelColdStoreSource,
    ModelRetentionItem,
)

MANIFEST_NAME = "manifest.jsonl"
_DAY = 86400
_CHUNK = 1024 * 1024


def class_name(source: ModelColdStoreSource) -> str:
    return f"cold-store:{source.name}"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def copy_file(source: Path, dest: Path) -> None:
    """Copy ``source`` to ``dest`` through a partial name, so a half copy never holds the final name."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    shutil.copyfile(source, partial)
    with partial.open("rb") as handle:
        os.fsync(handle.fileno())
    os.replace(partial, dest)


@dataclass(frozen=True)
class ColdStoreIO:
    """The two effects of the move a test may replace: the copy and the hash read."""

    copy: Callable[[Path, Path], None] = copy_file
    sha256: Callable[[Path], str] = sha256_of


def cold_store_refusals(
    store: ModelColdStore, bound: ModelColdStoreBound | None
) -> list[str]:
    """Every refusal text of a cold store declaration (empty when valid)."""
    if bound is None:
        return ["the contract declares no cold_store bounds"]
    refusals: list[str] = []
    for source in store.sources:
        if source.min_age_days < bound.min_age_days:
            refusals.append(
                f"{source.name}: min_age_days {source.min_age_days} is below the contract minimum {bound.min_age_days}"
            )
        if not os.path.isabs(source.glob):
            refusals.append(f"{source.name}: glob {source.glob!r} is not absolute")
        if ".." in Path(source.glob).parts:
            refusals.append(f"{source.name}: glob {source.glob!r} holds '..'")
        for pattern in source.exclude:
            if not os.path.isabs(pattern):
                refusals.append(f"{source.name}: exclude {pattern!r} is not absolute")
    target = store.archive_target
    if target is not None:
        if not os.path.isabs(target):
            refusals.append(f"archive_target {target!r} is not absolute")
        else:
            real_target = os.path.realpath(target)
            for source in store.sources:
                prefix = _static_prefix(source.glob)
                if _inside(real_target, os.path.realpath(prefix)):
                    refusals.append(
                        f"archive_target {target} sits inside the {source.name} source"
                    )
    return refusals


def _static_prefix(pattern: str) -> str:
    parts: list[str] = []
    for part in Path(pattern).parts:
        if glob.has_magic(part):
            break
        parts.append(part)
    return str(Path(*parts)) if parts else "/"


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _protected(path: Path, bound: ModelColdStoreBound) -> bool:
    if any(part in bound.protected_names for part in path.parts):
        return True
    name = path.name.lower()
    return any(
        fnmatch.fnmatch(name, pattern.lower()) for pattern in bound.protected_file_globs
    )


def _excluded(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def target_ready(store: ModelColdStore) -> bool:
    """True when a real move may run: a target is declared and its folder exists (the volume is mounted)."""
    return store.archive_target is not None and Path(store.archive_target).is_dir()


def _destination(
    target: Path, host: str, source: ModelColdStoreSource, path: Path
) -> Path:
    return target / host / source.name / str(path).lstrip(os.sep)


def _append_manifest(manifest: Path, record: dict[str, object]) -> None:
    manifest.parent.mkdir(parents=True, exist_ok=True)
    with manifest.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _move_one(
    path: Path,
    dest: Path,
    manifest: Path,
    *,
    io: ColdStoreIO,
    archived_at: str,
    name: str,
    out: _Pass,
) -> bool:
    """Copy, verify on the target, write the manifest line, delete the source: stop at the first step that fails."""
    before = path.stat()
    digest = io.sha256(path)
    try:
        io.copy(path, dest)
        copied = io.sha256(dest)
    except OSError as exc:
        out.errors.append(f"{path}: cold store copy {describe_error(exc)}")
        dest.unlink(missing_ok=True)
        return False
    if copied != digest or dest.stat().st_size != before.st_size:
        out.keep(name, str(path), "verify_failed")
        out.errors.append(f"{path}: cold store verify failed, source kept")
        dest.unlink(missing_ok=True)
        return False
    after = path.stat()
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        out.keep(name, str(path), "changed_during_copy")
        dest.unlink(missing_ok=True)
        return False
    try:
        _append_manifest(
            manifest,
            {
                "source_path": str(path),
                "size": before.st_size,
                "sha256": digest,
                "archived_at": archived_at,
                "archived_to": str(dest),
            },
        )
        path.unlink()
    except OSError as exc:
        out.errors.append(
            f"{path}: cold store manifest or delete {describe_error(exc)}"
        )
        return False
    return True


def run_cold_store(
    store: ModelColdStore,
    bound: ModelColdStoreBound,
    *,
    host: str,
    now: float,
    uid: int,
    dry_run: bool,
    out: _Pass,
    io: ColdStoreIO | None = None,
) -> None:
    """One pass of every source of the cold store; per source the items name what moves (or would, in a dry run)."""
    io = io or ColdStoreIO()
    real = not dry_run and target_ready(store)
    if not dry_run and store.archive_target is not None and not real:
        out.errors.append(
            f"cold store: archive_target {store.archive_target} is not an existing folder: a real run would move nothing"
        )
    target = Path(store.archive_target) if store.archive_target else None
    archived_at = datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for source in store.sources:
        name = class_name(source)
        out.begin(name)
        cutoff = now - source.min_age_days * _DAY
        seen: set[str] = set()
        for match in sorted(
            glob.glob(source.glob, recursive=True, include_hidden=True)
        ):
            if out.spent():
                out.errors.append(f"{name}: time budget spent")
                break
            if match in seen:
                continue
            seen.add(match)
            path = Path(match)
            try:
                info = path.lstat()
            except OSError:
                continue
            if not _is_plain_file(info.st_mode):
                continue
            if info.st_uid != uid:
                out.keep(name, match, "foreign_owner")
            elif _protected(path, bound):
                out.keep(name, match, "protected")
            elif _excluded(match, source.exclude):
                out.keep(name, match, "excluded")
            elif info.st_mtime >= cutoff:
                out.keep(name, match, "too_new")
            else:
                dest = (
                    _destination(target, host, source, path)
                    if target is not None
                    else None
                )
                out.propose(
                    ModelRetentionItem(
                        class_name=name,
                        path=match,
                        bytes=info.st_size,
                        action="archive_move",
                        archived_to=str(dest) if dest is not None else "",
                    )
                )
                if (
                    real
                    and dest is not None
                    and target is not None
                    and _move_one(
                        path,
                        dest,
                        target / host / MANIFEST_NAME,
                        io=io,
                        archived_at=archived_at,
                        name=name,
                        out=out,
                    )
                ):
                    out.archived_one(name)
                    out.done(name, info.st_size, match)


def _is_plain_file(mode: int) -> bool:
    return stat.S_ISREG(mode)
