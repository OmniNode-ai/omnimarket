# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host disk reading event and its typed failure (OMN-23865).

One ``ModelHostDiskRead`` per host run, on the overlay's read topic: free and total bytes per declared volume and the
consumers by class. One ``ModelHostDiskReadFailed`` on the overlay's failed topic when the run could not publish a sound
reading. node_projection_host_disk keeps the newest reading per host and class; OMN-23866's compute reads that
projection and nothing else.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DiskClassName = Literal[
    "uv_cache",
    "docker_images",
    "docker_build_cache",
    "docker_volumes",
    "docker_exited_containers",
    "worktrees",
    "lab_run",
    "lab_database",
    "temp",
    "user_cache",
]
FILESYSTEM_CLASSES: tuple[DiskClassName, ...] = ("uv_cache", "worktrees", "lab_run")
DOCKER_CLASSES: tuple[DiskClassName, ...] = (
    "docker_images",
    "docker_build_cache",
    "docker_volumes",
    "docker_exited_containers",
)
ALL_CLASSES: tuple[DiskClassName, ...] = FILESYSTEM_CLASSES + DOCKER_CLASSES
#: Read and published only on a host that declares a root for them (OMN-28171): the lab database folders, the temp
#: folder and the user caches. ``ALL_CLASSES`` stays the set every host reading carries.
OPTIONAL_CLASSES: tuple[DiskClassName, ...] = ("lab_database", "temp", "user_cache")
FailureReason = Literal[
    "volume_unreadable", "class_sizes_exceed_volume", "publish_refused"
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelDiskGroup(_Frozen):
    """The entries of one class that share a package and a revision (a copy count above one is the waste).

    For worktrees and lab-run folders the entry name is the ``package`` and ``revision`` is empty.
    """

    package: str
    revision: str
    copies: int = Field(ge=1)
    bytes: int = Field(ge=0)
    #: None where the class has no last-use time to read (docker reports sizes only).
    newest_use_age_seconds: int | None = Field(ge=0, default=None)
    oldest_use_age_seconds: int | None = Field(ge=0, default=None)
    held_copies: int = Field(ge=0)
    owners: tuple[str, ...] = ()
    #: True: the folder holds uncommitted or unpushed own work. False: it was checked and holds none. None: not
    #: checked, and the fill rule never takes a folder that was not checked (OMN-28167). Left off the wire when None.
    own_work: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    #: True: the job reading ran out of its total time before this folder was checked. It is never a candidate, by
    #: any rule (OMN-28934). Left off the wire when False.
    scan_unreached: bool = Field(default=False, exclude_if=lambda v: not v)


class ModelDiskClassReading(_Frozen):
    """One class on one host: read (with its groups), or unread with the reason, never a guessed size."""

    class_name: DiskClassName
    status: Literal["read", "unread"]
    unread_reason: str = ""
    total_bytes: int = Field(ge=0, default=0)
    entry_count: int = Field(ge=0, default=0)
    revision_count: int = Field(ge=0, default=0)
    #: Largest first, at most the overlay's ``max_groups_per_class``; the totals above cover every entry.
    groups: tuple[ModelDiskGroup, ...] = ()
    groups_omitted: int = Field(ge=0, default=0)
    #: Folders the job reading did not reach inside its total time (OMN-28934).
    unread_folders: int = Field(ge=0, default=0, exclude_if=lambda v: not v)
    #: Git stores kept because a folder was passed over unread and they hold an object no remote ref reaches, or
    #: could not be checked for one (OMN-28825).
    kept_object_stores: int = Field(ge=0, default=0, exclude_if=lambda v: not v)
    #: Same-user processes that refused a read: an entry one of them holds may not be marked held.
    unreadable_process_count: int = Field(ge=0, default=0)
    #: The declared volume the class's root lies on; "" when not stated or on no declared volume.
    volume_path: str = Field(default="", exclude_if=lambda v: not v)
    #: The folder the entries of a filesystem class lie in, so an alarm can name one by its path; "" when not stated.
    root_path: str = Field(default="", exclude_if=lambda v: not v)


class ModelHostDiskVolume(_Frozen):
    path: NonEmptyStr
    total_bytes: int = Field(ge=0)
    free_bytes: int = Field(ge=0)
    used_bytes: int = Field(ge=0)
    #: File slots (inodes) on the volume. None where the filesystem reports no
    #: file-node count (f_files 0); otherwise both are set, never one alone.
    total_inodes: int | None = Field(default=None, ge=1)
    used_inodes: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _inodes_pair(self) -> ModelHostDiskVolume:
        if (self.total_inodes is None) != (self.used_inodes is None):
            raise ValueError("total_inodes and used_inodes must be set together")
        if (
            self.total_inodes is not None
            and self.used_inodes is not None
            and self.used_inodes > self.total_inodes
        ):
            raise ValueError("used_inodes exceeds total_inodes")
        return self


class ModelHostDiskRead(_Frozen):
    """Published on the read topic, one per host run."""

    correlation_id: NonEmptyStr
    host_name: NonEmptyStr
    read_at: datetime
    volumes: tuple[ModelHostDiskVolume, ...] = Field(min_length=1)
    classes: tuple[ModelDiskClassReading, ...] = Field(min_length=1)
    #: Job names and run ids the reader knows to have ended. A job not named here has not ended (OMN-28167).
    ended_jobs: tuple[str, ...] = Field(default=(), exclude_if=lambda v: not v)
    #: Job names and tickets with an open claim. A folder carrying one is never taken (OMN-28167).
    open_jobs: tuple[str, ...] = Field(default=(), exclude_if=lambda v: not v)
    #: The work record could not be read, so ended and open jobs above are unknown, not empty.
    jobs_unread: bool = Field(default=False, exclude_if=lambda v: not v)


class ModelHostDiskReadFailed(_Frozen):
    """Published on the failed topic; a failed run publishes no read event."""

    correlation_id: NonEmptyStr
    host_name: NonEmptyStr
    read_at: datetime
    reason: FailureReason
    detail: NonEmptyStr


__all__: list[str] = [
    "ALL_CLASSES",
    "DOCKER_CLASSES",
    "FILESYSTEM_CLASSES",
    "OPTIONAL_CLASSES",
    "DiskClassName",
    "FailureReason",
    "ModelDiskClassReading",
    "ModelDiskGroup",
    "ModelHostDiskRead",
    "ModelHostDiskReadFailed",
    "ModelHostDiskVolume",
]
