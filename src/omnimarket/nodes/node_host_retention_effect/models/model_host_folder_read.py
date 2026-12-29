# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The records of the list-only read of a host's folders, and the plain facts its decisions take."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FolderResult = Literal["used", "unused", "not_seen"]
FolderScope = Literal["ok", "incomplete", "blocked"]
OutsideAlias = Literal["none", "proven", "unresolved"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelHostFolderReadRequest(_Frozen):
    """What to read. ``overlay_file`` empty is the node's own road to its settings. ``parents`` empty means the parents of the paths the host's row declares."""

    host_name: str = Field(min_length=1)
    overlay_file: str = ""
    parents: tuple[str, ...] = ()
    class_budget_seconds: float = Field(ge=0)


class ModelHostFolderParent(_Frozen):
    path: str
    listing: Literal["complete", "incomplete"]
    reason: str


class ModelHostFolderCandidate(_Frozen):
    path: str
    parent: str
    result: FolderResult
    scope: FolderScope
    folder_class: str
    reason: str
    device: int | None
    inode: int | None
    owner_uid: int | None
    signature: str | None
    bytes_apparent: int | None
    bytes_would_come_back: int | None
    outside_linked_files: int | None
    outside_links_in_package_store: int | None


class ModelHostFolderReadResult(_Frozen):
    host: str
    status: Literal["ok", "no_parents_declared", "refused"]
    refusals: tuple[str, ...] = ()
    reading_scope: Literal["single_reading"] = "single_reading"
    parents: tuple[ModelHostFolderParent, ...] = ()
    folders: tuple[ModelHostFolderCandidate, ...] = ()
    # How many processes refused a read; None when that could not be counted.
    processes_not_read: int | None = None
    # Why folders are blocked, as (fact, number of folders).
    blocked_reasons: tuple[tuple[str, int], ...] = ()


class ModelHostFolderScopeFacts(_Frozen):
    """What one reading learned about whether a folder may be judged at all."""

    is_symlink: bool
    holds_another_parent: bool
    has_outside_linked_file: bool
    has_protected_name: bool
    has_nested_git: bool
    has_special_entry: bool
    has_mount_point_inside: bool
    overlaps_archive_destination: bool
    outside_alias: OutsideAlias
    mount_table_read: bool
    archive_destinations_read: bool
    walk_finished: bool


class ModelHostFolderInodeFact(_Frozen):
    """One inode inside a folder. ``links_under_package_store`` is None when the store was not read."""

    size: int
    allocated_bytes: int
    kind: Literal["file", "directory", "symlink", "other"]
    links_inside: int
    links_total: int
    links_under_package_store: int | None


class ModelHostFolderSizes(_Frozen):
    bytes_apparent: int | None
    bytes_would_come_back: int | None
    outside_linked_files: int | None
    outside_links_in_package_store: int | None


class ModelHostFolderReadReportRequest(_Frozen):
    """One report of the read, after a pass. ``started`` is the monotonic second the pass began."""

    host_name: str = Field(min_length=1)
    started: float
    entry_seconds: float = Field(gt=0)


class ModelHostFolderReadReport(_Frozen):
    """The line that was printed."""

    line: dict[str, object]
