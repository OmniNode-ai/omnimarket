# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the draft merge reading."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumDraftMergeReading(StrEnum):
    """What merging the head into its base would do, as read from a local clone."""

    NOTHING = "merge-changes-nothing"
    ALL_ON_BASE = "conflicts-but-every-hunk-on-base"
    CHANGES = "merge-changes-base"
    CONFLICT = "conflicts-with-hunks-not-on-base"
    UNREAD = "unread"


class ModelDraftUnderReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    ticket: str = ""
    head_sha: str = ""
    base_ref: str = ""
    created_at: str = ""


class ModelDraftMergeReadingRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    drafts: tuple[ModelDraftUnderReading, ...]
    clones_root: str
    scratch_dir: str
    clone_aliases: dict[str, str] = {}


class ModelDraftMergeRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    number: int
    ticket: str = ""
    reading: EnumDraftMergeReading
    detail: str = ""
    base_ref: str = ""
    base_sha: str = ""
    head_sha: str = ""
    merge_base: str = ""
    merge_files: int | None = None
    conflict_files: int | None = None
    hunks: int | None = None
    hunks_on_base: int | None = None
    files: tuple[str, ...] = ()
    merge_paths: tuple[str, ...] = ()
    newer_same_files: tuple[int, ...] = ()
    newer_covers_files: tuple[int, ...] = ()


class ModelDraftMergeReadingResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelDraftMergeRow, ...]
