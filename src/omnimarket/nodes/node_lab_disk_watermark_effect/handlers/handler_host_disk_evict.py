# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host disk executor: it takes one evict command, re-checks each folder and removes it (OMN-28167)."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnimarket.models.model_host_disk_orchestrator import (
    EnumHostDiskFailureReason,
    ModelHostDiskEvictCompleted,
    ModelHostDiskEvictFailed,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskEvictInput,
    ModelHostDiskRemovalRecord,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.protocols.protocol_host_disk_folder_checks import (
    ProtocolHeldPaths,
    ProtocolHostDiskFolderChecks,
)

if TYPE_CHECKING:
    from omnibase_core.models.container.model_onex_container import ModelONEXContainer


class HandlerHostDiskEvict:
    """Executes one evict command on this host: each folder is checked again directly before its own removal.

    A command for another host, past its deadline, for a class with no root here, or made of anything but folders is
    refused whole, and so is any command while the ledger cannot be read or no folder checks are wired. In practice
    mode nothing is removed. Where the input names a records file, each removal and would-removal is appended to it
    first, and a folder whose record cannot be written is kept.
    """

    #: The clock the deadline is read against.
    now: Callable[[], datetime] = staticmethod(lambda: datetime.now(UTC))

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @staticmethod
    def folder_refusal(
        *,
        name: str,
        is_symlink: bool,
        held: bool,
        own_work: bool | None,
        open_names: frozenset[str],
        owner: str,
    ) -> str:
        """Why the folder ``name`` must not be removed now, or "" when it may be.

        Checked in this order, returning the first that applies:
        "not one folder name" when name is empty, ".", ".." or holds "/";
        "symlink" when is_symlink;
        "held by a process" when held;
        "own work" when own_work is True;
        "own work not checked" when own_work is None;
        "open claim" when name is in open_names, or owner is non-blank and in open_names.
        """
        if not name or name in (".", "..") or "/" in name:
            return "not one folder name"
        if is_symlink:
            return "symlink"
        if held:
            return "held by a process"
        if own_work is True:
            return "own work"
        if own_work is None:
            return "own work not checked"
        if name in open_names or (owner.strip() and owner in open_names):
            return "open claim"
        return ""

    @staticmethod
    def unit_members(name: str, suffixes: tuple[str, ...]) -> tuple[str, ...]:
        """The folder names judged as one with ``name``: a run folder and its context folders."""
        stem = next(
            (
                name[: -len(suffix)]
                for suffix in suffixes
                if name.endswith(suffix) and len(name) > len(suffix)
            ),
            name,
        )
        return (stem, *(f"{stem}{suffix}" for suffix in suffixes))

    @staticmethod
    def is_held(path: Path, refs: ProtocolHeldPaths) -> bool:
        """A process works inside the folder or names it; a name that only starts like it also counts."""
        return any(d == path or path in d.parents for d in refs.directories) or any(
            str(path) in blob for blob in refs.blobs
        )

    @staticmethod
    def delete(path: Path) -> None:
        """Remove one folder or file; read-only folders inside it are made writable and tried again."""
        if not path.is_dir():
            path.unlink()
            return

        def make_writable(
            function: Callable[[str], object], failed: str, _: object
        ) -> None:
            for folder in (os.path.dirname(failed), failed):
                if os.path.isdir(folder) and not os.path.islink(folder):
                    os.chmod(folder, 0o700)
            function(failed)

        shutil.rmtree(path, onexc=make_writable)

    @staticmethod
    def append_record(records_file: Path, record: ModelHostDiskRemovalRecord) -> None:
        """Append one record as a JSON line and sync it to the drive."""
        records_file.parent.mkdir(parents=True, exist_ok=True)
        with records_file.open("a", encoding="utf-8") as stream:
            stream.write(record.model_dump_json() + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def handle(
        self, request: ModelHostDiskEvictInput
    ) -> ModelHostDiskEvictCompleted | ModelHostDiskEvictFailed:
        evict = request.evict
        command = evict.command
        settings = request.job_reading

        def failed(
            reason: EnumHostDiskFailureReason, detail: str
        ) -> ModelHostDiskEvictFailed:
            return ModelHostDiskEvictFailed(
                idempotency_key=evict.idempotency_key,
                host_name=command.host_name,
                class_name=command.class_name,
                reason=reason,
                detail=detail[:1500],
            )

        refused = EnumHostDiskFailureReason.REFUSED
        wanted: type[Any] = ProtocolHostDiskFolderChecks
        checks: ProtocolHostDiskFolderChecks | None = self._container.get_service(
            wanted
        )
        root_text = request.roots.get(command.class_name)
        if checks is None:
            return failed(refused, "no folder checks are wired")
        if command.host_name != request.host_name:
            return failed(refused, f"command is not for host {request.host_name}")
        if self.now() > evict.deadline_at:
            return failed(refused, "command is past its deadline")
        if root_text is None:
            return failed(refused, "no root declared for this class")
        if command.prune_to_bytes is not None or any(
            t.revision for t in command.targets
        ):
            return failed(refused, "not a command of whole folders")
        if checks.jobs(tuple(t.package for t in command.targets), settings) is None:
            return failed(refused, "the ledger could not be read")
        # The process table names a working directory by its real path, so the root is resolved before it is compared.
        declared_root = Path(root_text)
        root = declared_root.resolve()
        class_roots = tuple(Path(text) for text in request.roots.values())
        search_file = (
            None
            if request.reading_file is None
            else checks.borrower_search_file(request.reading_file)
        )
        removed = 0
        freed = 0
        notes: list[str] = []
        errors: list[str] = []

        def unit_refusal(name: str) -> str:
            """Why ``name`` or a folder judged with it must be kept, or "", read directly before its removal."""
            if name in ("", ".", "..") or "/" in name:
                return "not one folder name"
            members = [name]
            for member in self.unit_members(name, settings.companion_suffixes):
                if member == name or not os.path.lexists(root / member):
                    continue
                if member not in wanted_names:
                    return f"its companion {member} is not in the command"
                members.append(member)
            # The walks are slow, so what the ledger and the processes hold is read after them.
            own_works = [
                None
                if (root / member).is_symlink()
                else checks.own_work(root / member, settings)
                for member in members
            ]
            jobs = checks.jobs(tuple(members), settings)
            if jobs is None:
                return "the ledger could not be read"
            refs = checks.process_references()
            # Last of all, so that what changed during the checks above is read again before the removal.
            borrows = checks.read_borrows(
                class_roots,
                settings,
                state_file=search_file,
            )
            for member, own_work in zip(members, own_works, strict=True):
                path = root / member
                why = self.folder_refusal(
                    name=member,
                    is_symlink=path.is_symlink(),
                    held=refs is None
                    or self.is_held(path, refs)
                    or self.is_held(declared_root / member, refs),
                    own_work=own_work,
                    open_names=frozenset(jobs[1]),
                    owner=checks.job_of(member, settings.job_name_patterns),
                )
                if not why:
                    borrowed = checks.borrowed(path, borrows)
                    if borrowed:
                        why = "borrowed by another clone"
                    elif borrowed is None:
                        why = "borrowers of its git objects not known"
                if why:
                    return why if member == name else f"its companion {member}: {why}"
            return ""

        def gone(name: str) -> bool:
            plain = name not in ("", ".", "..") and "/" not in name
            return plain and not os.path.lexists(root / name)

        wanted_names = frozenset(t.package for t in command.targets)
        # One folder at a time: it may come into use while the folders before it are judged and removed.
        for target in command.targets:
            name = target.package
            path = root / name
            if gone(name):
                notes.append(f"{name}: already gone")
                continue
            why = unit_refusal(name)
            if why:
                notes.append(f"{name}: kept, {why}")
                continue
            if request.records_file is not None:
                record = ModelHostDiskRemovalRecord(
                    host_name=command.host_name,
                    drive=str(
                        next(p for p in (path, *path.parents) if os.path.ismount(p))
                    ),
                    class_name=command.class_name,
                    path=str(path),
                    bytes=target.bytes,
                    reason=str(target.reason),
                    owner=checks.job_of(name, settings.job_name_patterns),
                    practice_mode=evict.practice_mode,
                    recorded_at=self.now(),
                    run_id=evict.run_id,
                    idempotency_key=evict.idempotency_key,
                )
                try:
                    self.append_record(Path(request.records_file), record)
                except OSError as exc:
                    errors.append(f"{name}: kept, not recorded ({type(exc).__name__})")
                    continue
            if not evict.practice_mode:
                try:
                    self.delete(path)
                except OSError as exc:
                    errors.append(f"{name}: {type(exc).__name__}")
                    continue
                freed += target.bytes
            removed += 1
        if errors:
            return failed(
                EnumHostDiskFailureReason.EFFECT_ERROR,
                f"removed {removed}; failed: " + "; ".join(errors + notes),
            )
        return ModelHostDiskEvictCompleted(
            idempotency_key=evict.idempotency_key,
            host_name=command.host_name,
            class_name=command.class_name,
            practice_mode=evict.practice_mode,
            evicted_count=removed,
            bytes_freed=freed,
            detail="; ".join(notes)[:1500],
        )
