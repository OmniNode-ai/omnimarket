# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the ledger day archive and its search."""

from __future__ import annotations

import datetime as dt
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.topic_archive.models import EnumArchiveEncryption

MANIFEST_PREFIX = "ledger-archive/"
MANIFEST_SUFFIX = ".manifest.json"
manifest_prefix = MANIFEST_PREFIX
manifest_suffix = MANIFEST_SUFFIX


class ModelLedgerArchiveRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    partition: int = Field(ge=0)
    kafka_offset: int = Field(ge=0)
    ledger_entry_id: str
    event_key: bytes | None
    event_value: bytes
    onex_headers: str
    envelope_id: str | None
    correlation_id: str | None
    event_type: str | None
    source: str | None
    event_timestamp: dt.datetime | None
    ledger_written_at: dt.datetime


class EnumLedgerArchiveVerdict(StrEnum):
    LISTED = "listed"
    ALREADY_LISTED = "already_listed"
    EMPTY = "empty"
    REFUSED = "refused"
    MISMATCH = "mismatch"


class ModelLedgerArchiveRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    day: dt.date
    # Where the copies go and the age public key that seals them. Empty only
    # when the caller registers the effects in the container instead. There is
    # no private key field: the archiving host seals and cannot open.
    copy_dirs: list[Path] = Field(default_factory=list)
    age_recipient: str = ""
    # Empty reads the database the libpq variables name.
    dsn: str = ""

    @field_validator("topic")
    @classmethod
    def _topic(cls, value: str) -> str:
        if not value or not re.fullmatch(r"[A-Za-z0-9._-]+", value):
            raise ValueError("topic must be non-empty and only [A-Za-z0-9._-]")
        return value


class ModelLedgerDayRead(BaseModel):
    """One day and topic to read from the ledger."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    day: dt.date
    dsn: str = ""


class ModelLedgerDayRows(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: list[ModelLedgerArchiveRow]


class ModelLedgerDayParquet(BaseModel):
    """The rows as one Parquet file, and the sha256 of the rows themselves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    data: bytes
    content_sha256: str


class ModelLedgerArchiveFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    table: Literal["event_ledger"] = "event_ledger"
    day: dt.date
    topic: str
    rows: int = Field(ge=0)
    content_sha256: str
    object_name: str
    object_sha256: str
    encryption: EnumArchiveEncryption
    listed_at: dt.datetime


class ModelLedgerArchiveResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumLedgerArchiveVerdict
    file: ModelLedgerArchiveFile | None = None
    reason: str = ""


class ModelLedgerArchiveSearchRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str | None = None
    day: dt.date | None = None
    envelope_id: str | None = None
    correlation_id: str | None = None
    text: str | None = None
    copy_dir: Path | None = None
    age_recipient: str = ""
    age_identity_file: Path | None = None
    # None answers every matching row.
    limit: int | None = Field(default=None, gt=0)


class ModelLedgerArchiveSearchResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: list[ModelLedgerArchiveRow] = Field(default_factory=list)
    files_read: int = 0
    truncated: bool = False
    unreadable: list[str] = Field(default_factory=list)


__all__ = [
    "MANIFEST_PREFIX",
    "MANIFEST_SUFFIX",
    "EnumArchiveEncryption",
    "EnumLedgerArchiveVerdict",
    "ModelLedgerArchiveFile",
    "ModelLedgerArchiveRequest",
    "ModelLedgerArchiveResult",
    "ModelLedgerArchiveRow",
    "ModelLedgerArchiveSearchRequest",
    "ModelLedgerArchiveSearchResult",
    "ModelLedgerDayParquet",
    "ModelLedgerDayRead",
    "ModelLedgerDayRows",
    "manifest_prefix",
    "manifest_suffix",
]
