# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""NodeFileRetention -- retires aged files named in the retention contract.

The sibling of the table pass in ``handler_retention_cleanup``: the same
contract (``retention_policy.file_retention``) declares each unbounded lab path
with the keep window its readers set and an action, so one timer per host runs
the tables and the files together (OMN-17427).

A *unit* is one file or one directory matched by an entry's ``pattern`` under
its ``path``. A unit is retired only when every file inside it is older than
``keep_days``; one recent file keeps the whole unit. ``keep_days`` has a floor
of seven days: nothing modified in the last week is ever touched.

Actions:

``delete``
    Remove the unit.
``archive``
    History an operator may want back. Compress the unit into
    ``<archive_root>/<host>/<entry name>/``, read the copy back and compare
    checksums with every source file, and only then remove the local unit.
    With no archive tree, or on any mismatch, nothing is removed.

Never touched: symlinks (not followed, not removed), anything named
``memory`` or ``MEMORY.md``, and the live ledger. Dry run lists what would be
retired and writes and removes nothing.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import gzip
import hashlib
import os
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import zlib
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import IO, Literal, Protocol

import yaml

from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_references import (
    HandlerRetentionReferences,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    MIN_KEEP_DAYS as MIN_KEEP_DAYS,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionEntry as FileRetentionEntry,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionItemResult as FileRetentionItemResult,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionPolicy as FileRetentionPolicy,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionRequest as FileRetentionRequest,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionResult as FileRetentionResult,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_references import (
    ModelRetentionReferencesRequest,
)

_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"
_PROTECTED_NAMES: frozenset[str] = frozenset({"memory", "MEMORY.md"})
_PROTECTED_PREFIX = "ROLLING_WORK_LEDGER"
_CHUNK = 1 << 20


def load_file_policy(contract_path: Path = _CONTRACT_PATH) -> FileRetentionPolicy:
    raw = yaml.safe_load(contract_path.read_text()) or {}
    block = (raw.get("retention_policy") or {}).get("file_retention")
    if not block:
        msg = f"contract.yaml at {contract_path} declares no retention_policy.file_retention"
        raise RuntimeError(msg)
    return FileRetentionPolicy.model_validate(block)


def default_host() -> str:
    return os.environ.get("ONEX_RETENTION_HOST") or socket.gethostname().split(".")[0]


class _Unit:
    __slots__ = ("bytes", "files", "newest", "path")

    def __init__(self, path: Path) -> None:
        self.path = path
        self.files: list[Path] = []
        self.bytes = 0
        self.newest = 0.0


def _is_protected(path: Path) -> bool:
    return (
        path.name in _PROTECTED_NAMES
        or path.name == ".git"
        or path.name[: len(_PROTECTED_PREFIX)] in (_PROTECTED_PREFIX,)
    )


def _walk(path: Path) -> Iterator[Path]:
    """Regular files under ``path``, without following links or entering memory."""
    if path.is_symlink() or _is_protected(path):
        return
    if path.is_dir():
        for child in sorted(path.iterdir()):
            yield from _walk(child)
    elif path.is_file():
        yield path


def _measure(path: Path) -> _Unit:
    unit = _Unit(path)
    for file in _walk(path):
        st = file.lstat()
        unit.files.append(file)
        unit.bytes += st.st_size
        unit.newest = max(unit.newest, st.st_mtime)
    return unit


def _units(root: Path, entry: FileRetentionEntry) -> list[_Unit]:
    out: list[_Unit] = []
    for match in sorted(root.glob(entry.pattern)):
        rel = match.relative_to(root)
        if match.is_symlink() or _is_protected(match):
            continue
        if any(
            fnmatch.fnmatch(part, pat) for part in rel.parts for pat in entry.exclude
        ):
            continue
        if not (match.is_file() or match.is_dir()):
            continue
        if match.is_dir() and any(match.rglob(".git")):
            continue
        unit = _measure(match)
        if unit.files:
            out.append(unit)
    return out


def _sha256(stream_chunks: Iterator[bytes]) -> str:
    digest = hashlib.sha256()
    for chunk in stream_chunks:
        digest.update(chunk)
    return digest.hexdigest()


def _file_chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            yield chunk


def _handle_chunks(handle: IO[bytes]) -> Iterator[bytes]:
    while chunk := handle.read(_CHUNK):
        yield chunk


def _gz_chunks(path: Path) -> Iterator[bytes]:
    with gzip.open(path, "rb") as handle:
        while chunk := handle.read(_CHUNK):
            yield chunk


def _write_archive(src: Path, dest: Path) -> None:
    """Compress ``src`` (a file or a directory) to ``dest``, gzip or tar.gz."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        with tarfile.open(dest, "w:gz") as tar:
            for file in _walk(src):
                tar.add(
                    file,
                    arcname=str(Path(src.name) / file.relative_to(src)),
                    recursive=False,
                )
    else:
        with src.open("rb") as raw, gzip.open(dest, "wb") as out:
            shutil.copyfileobj(raw, out, _CHUNK)


def _verify_archive(src: Path, dest: Path) -> None:
    """Read the archive back and compare every source file by sha256."""
    try:
        _compare_archive(src, dest)
    except (EOFError, tarfile.TarError, zlib.error) as exc:
        msg = f"archive verify failed: {dest.name} unreadable ({exc})"
        raise OSError(msg) from exc


def _compare_archive(src: Path, dest: Path) -> None:
    if src.is_dir():
        with tarfile.open(dest, "r:gz") as tar:
            members = {m.name: m for m in tar.getmembers() if m.isfile()}
            for file in _walk(src):
                name = str(Path(src.name) / file.relative_to(src))
                member = members.pop(name, None)
                # extractfile streams the member's bytes into memory and writes no
                # path to disk, so the extraction filter (extract/extractall only)
                # has nothing to constrain; the name is looked up, never joined.
                extracted = tar.extractfile(member) if member else None
                if member is None or extracted is None:
                    msg = f"archive verify failed: {name} missing from {dest.name}"
                    raise OSError(msg)
                if _sha256(_handle_chunks(extracted)) != _sha256(_file_chunks(file)):
                    msg = f"archive verify failed: checksum differs for {name}"
                    raise OSError(msg)
            if members:
                msg = f"archive verify failed: {dest.name} holds files the source lacks"
                raise OSError(msg)
        return
    if _sha256(_gz_chunks(dest)) != _sha256(_file_chunks(src)):
        msg = f"archive verify failed: checksum differs for {src.name}"
        raise OSError(msg)


def _archive_dest(
    archive_root: Path, host: str, entry: FileRetentionEntry, rel: Path, is_dir: bool
) -> Path:
    suffix = ".tar.gz" if is_dir else ".gz"
    return archive_root / host / entry.name / rel.parent / (rel.name + suffix)


def _ensure_archive(src: Path, dest: Path) -> int:
    """Leave a verified copy of ``src`` at ``dest``; reuse one that still verifies."""
    if dest.exists():
        # A different archive can be the only remaining copy of an earlier run.
        # Refuse the collision; never unlink or overwrite it to make a retry pass.
        _verify_archive(src, dest)
        return dest.stat().st_size
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".archive-", dir=dest.parent)
    os.close(fd)
    staging = Path(name)
    try:
        _write_archive(src, staging)
        _verify_archive(src, staging)
        # Exclusive creation works on the archive's cloud filesystem as well as
        # local disks, and cannot replace a concurrent run's archive.
        with staging.open("rb") as source, dest.open("xb") as target:
            shutil.copyfileobj(source, target, _CHUNK)
        _verify_archive(src, dest)
    finally:
        staging.unlink(missing_ok=True)
    return dest.stat().st_size


def _has_marker(path: Path, marker: str) -> bool:
    """True when the sync client has set ``marker`` (an xattr name) on ``path``."""
    if hasattr(os, "getxattr"):
        try:
            os.getxattr(path, marker)
        except OSError:
            return False
        return True
    done = subprocess.run(
        ["xattr", "-p", marker, str(path)],
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


def _fingerprint(path: Path) -> tuple[int, int, int, int, str]:
    if path.is_symlink():
        raise OSError("source became a symlink")
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, _sha256(_file_chunks(path))


def _remove_verified(
    unit: _Unit, snapshots: dict[Path, tuple[int, int, int, int, str]]
) -> Iterator[Path]:
    # Validate the whole unit before the first unlink. A new file invalidates the
    # archive's coverage; a changed file needs another archive on a later run.
    if unit.path.is_dir() and any(unit.path.rglob(".git")):
        raise OSError("source acquired git metadata")
    if set(_walk(unit.path)) != set(unit.files) or any(
        _fingerprint(file) != snapshots[file] for file in unit.files
    ):
        raise OSError("source changed after archive verification")
    parents: set[Path] = set()
    for file in unit.files:
        if any(parent.is_symlink() for parent in file.parents):
            raise OSError("source parent became a symlink")
        if _fingerprint(file) != snapshots[file]:
            raise OSError("source changed before removal")
        file.unlink()
        yield file
        parent = file.parent
        while parent == unit.path or unit.path in parent.parents:
            parents.add(parent)
            parent = parent.parent
    # Empty directories only: protected files, symlinks and newly arrived files
    # survive even if a writer changes the tree after the last verification.
    for parent in sorted(parents, key=lambda path: len(path.parts), reverse=True):
        with suppress(OSError):
            parent.rmdir()


def _resolve(path: str) -> Path | None:
    expanded = os.path.expandvars(os.path.expanduser(path))
    if "$" in expanded:
        return None
    return Path(expanded)


_ROW_TOKEN = re.compile(r"[A-Za-z0-9_.-]+")


class ProtocolRowsReader(Protocol):
    """The bus rows loader's history-range read (``read_ledger_rows_range_via_node``)."""

    def __call__(
        self, reader: str, since: dt.datetime, until: dt.datetime | None = None
    ) -> tuple[str, ...]: ...


def _cited_in_rows(
    rows_reader: ProtocolRowsReader,
    reader: str,
    units: list[_Unit],
    now: dt.datetime,
) -> frozenset[str]:
    """The unit file names a ledger row cites, from the rows loader over the span the units cover."""
    names = {file.name for unit in units for file in unit.files}
    if not names:
        return frozenset()
    oldest = min(file.lstat().st_mtime for unit in units for file in unit.files)
    since = dt.datetime.fromtimestamp(oldest, dt.UTC) - dt.timedelta(days=1)
    cited: set[str] = set()
    for row in rows_reader(reader, since, now):
        cited.update(names.intersection(_ROW_TOKEN.findall(row)))
    return frozenset(cited)


class NodeFileRetention:
    """Retires aged files per the contract's ``file_retention`` entries."""

    def __init__(self, rows_reader: ProtocolRowsReader | None = None) -> None:
        self._rows_reader = rows_reader

    def handle(self, request: FileRetentionRequest) -> FileRetentionResult:
        host = request.host or default_host()
        archive_root = Path(request.archive_root) if request.archive_root else None
        items = [
            self._run_entry(entry, request, host, archive_root)
            for entry in request.entries
            if not request.only or entry.name in request.only
        ]
        return FileRetentionResult(
            host=host,
            dry_run=request.dry_run,
            items=items,
            files_eligible=sum(i.files_eligible for i in items),
            files_verified=sum(i.files_verified for i in items),
            files_removed=sum(i.files_removed for i in items),
            bytes_removed=sum(i.bytes_removed for i in items),
            files_archived=sum(i.files_archived for i in items),
            bytes_archived=sum(i.bytes_archived for i in items),
        )

    def _run_entry(
        self,
        entry: FileRetentionEntry,
        request: FileRetentionRequest,
        host: str,
        archive_root: Path | None,
    ) -> FileRetentionItemResult:
        if not entry.enabled:
            return FileRetentionItemResult(
                name=entry.name, status="disabled", action=entry.action
            )
        root = _resolve(entry.path)
        if root is None or not root.is_dir() or root.is_symlink():
            return FileRetentionItemResult(
                name=entry.name, status="absent", action=entry.action
            )
        note = ""
        if entry.action == "archive" and (
            archive_root is None or not archive_root.is_dir()
        ):
            if not request.dry_run:
                return FileRetentionItemResult(
                    name=entry.name, status="archive_unavailable", action=entry.action
                )
            note = "archive root unavailable: a live run would remove nothing"

        cutoff = (request.now - dt.timedelta(days=entry.keep_days)).timestamp()
        units = _units(root, entry)
        before = sum(u.bytes for u in units)
        try:
            references = (
                HandlerRetentionReferences().handle(
                    ModelRetentionReferencesRequest(
                        patterns=entry.reference_paths,
                        names=tuple(file.name for unit in units for file in unit.files),
                    )
                )
                if entry.reference_paths
                else None
            )
        except OSError as exc:
            return FileRetentionItemResult(
                name=entry.name,
                status="error",
                action=entry.action,
                bytes_before=before,
                bytes_after=before,
                error=f"reference readers: {exc}",
            )
        row_cited: frozenset[str] = frozenset()
        if entry.ledger_rows_reader:
            try:
                row_cited = _cited_in_rows(
                    self._rows_reader or read_ledger_rows_range_via_node,
                    entry.ledger_rows_reader,
                    units,
                    request.now,
                )
            except (LedgerRowsUnreadableError, OSError) as exc:
                return FileRetentionItemResult(
                    name=entry.name,
                    status="error",
                    action=entry.action,
                    bytes_before=before,
                    bytes_after=before,
                    error=f"ledger rows reader: {exc}",
                )
        referenced = 0
        counts = {
            "units": 0,
            "files": 0,
            "bytes": 0,
            "afiles": 0,
            "abytes": 0,
            "pending": 0,
            "pbytes": 0,
            "eligible": 0,
            "ebytes": 0,
            "verified": 0,
        }
        error = ""
        for unit in units:
            if any(file.name in row_cited for file in unit.files) or (
                references is not None
                and any(file.name in references.cited_names for file in unit.files)
            ):
                referenced += 1
                continue
            if unit.newest >= cutoff:
                continue
            counts["eligible"] += len(unit.files)
            counts["ebytes"] += unit.bytes
            try:
                snapshots = (
                    {file: _fingerprint(file) for file in unit.files}
                    if not request.dry_run
                    else {}
                )
                if entry.action == "archive" and archive_root is not None and not note:
                    dest = _archive_dest(
                        archive_root,
                        host,
                        entry,
                        unit.path.relative_to(root),
                        unit.path.is_dir(),
                    )
                    archived = 0
                    if request.dry_run:
                        if dest.exists():
                            _verify_archive(unit.path, dest)
                            counts["verified"] += len(unit.files)
                            if request.synced_marker and not _has_marker(
                                dest, request.synced_marker
                            ):
                                counts["pending"] += 1
                                counts["pbytes"] += unit.bytes
                        continue
                    archived = _ensure_archive(unit.path, dest)
                    counts["afiles"] += len(unit.files)
                    counts["abytes"] += archived
                    if (
                        not request.dry_run
                        and request.synced_marker
                        and not _has_marker(dest, request.synced_marker)
                    ):
                        counts["pending"] += 1
                        counts["pbytes"] += unit.bytes
                        continue
                    # Verify again after checking upload acknowledgement, directly
                    # before the per-file unchanged checks and removal.
                    _verify_archive(unit.path, dest)
                    counts["verified"] += len(unit.files)
                if not request.dry_run:
                    if references is not None:
                        HandlerRetentionReferences().handle(
                            ModelRetentionReferencesRequest(
                                patterns=entry.reference_paths,
                                expected_snapshot=references.snapshot,
                            )
                        )
                    for file in _remove_verified(unit, snapshots):
                        counts["files"] += 1
                        counts["bytes"] += snapshots[file][2]
                    counts["units"] += 1
            except OSError as exc:
                error = f"{unit.path.name}: {exc}"
                break
        status: Literal["ok", "dry_run", "error"] = (
            "error" if error else "dry_run" if request.dry_run else "ok"
        )
        return FileRetentionItemResult(
            name=entry.name,
            status=status,
            action=entry.action,
            files_eligible=counts["eligible"],
            bytes_eligible=counts["ebytes"],
            files_verified=counts["verified"],
            units_removed=counts["units"],
            files_removed=counts["files"],
            bytes_removed=counts["bytes"],
            files_archived=counts["afiles"],
            bytes_archived=counts["abytes"],
            bytes_before=before,
            bytes_after=before - counts["bytes"],
            units_pending_sync=counts["pending"],
            units_referenced=referenced,
            bytes_pending_sync=counts["pbytes"],
            error=error,
            note=note,
        )
