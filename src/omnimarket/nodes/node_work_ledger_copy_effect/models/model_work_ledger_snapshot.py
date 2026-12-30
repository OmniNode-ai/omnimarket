# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed rows, manifest, overlay and results of the work-ledger snapshot job and restore drill (OMN-22916)."""

from __future__ import annotations

import hashlib
import ipaddress
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

#: A sha256 digest as lower-case hex: the only text the manifest hashes, so it always encodes.
_Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


def host_key(name: str) -> str:
    """The name two spellings of one host share: case, a trailing dot and the domain suffix do not tell hosts apart."""
    bare = name.strip().rstrip(".").lower()
    try:
        return ipaddress.ip_address(bare).compressed
    except ValueError:
        return bare.split(".", 1)[0]


class EnumSnapshotOutcome(StrEnum):
    WRITTEN = "snapshot-written"
    REFUSED_SAME_HOST = "refused-same-host"
    REFUSED_NOT_STORE_HOST = "refused-not-on-store-host"
    REFUSED_EMPTY = "refused-empty-source"
    SOURCE_FAILED = "source-failed"
    STORE_FAILED = "store-failed"
    READBACK_MISMATCH = "readback-mismatch"


class EnumDrillOutcome(StrEnum):
    PASSED = "drill-passed"
    REFUSED_DAMAGED = "refused-damaged-snapshot"
    REFUSED_NO_SNAPSHOT = "refused-no-snapshot"
    REFUSED_SOURCE_REACHABLE = "refused-source-reachable"
    REFUSED_PROBE_FAILED = "refused-probe-failed"
    REFUSED_SAME_HOST = "refused-same-host"
    REFUSED_NOT_DRILL_HOST = "refused-not-on-drill-host"
    REBUILD_MISMATCH = "rebuild-mismatch"


class ModelLedgerRow(BaseModel):
    """One accepted ledger row: its sequence, its id and its text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=0)
    row_id: str = Field(min_length=1)
    text: str

    @property
    def digest(self) -> str:
        # Each field is length-prefixed, so no value can move a boundary between fields.
        body = "".join(
            f"{len(part)}:{part}" for part in (str(self.seq), self.row_id, self.text)
        )
        return hashlib.sha256(body.encode("utf-8")).hexdigest()


def digest_of_digests(digests: tuple[str, ...]) -> str:
    return hashlib.sha256("\n".join(digests).encode("ascii")).hexdigest()


def _manifest_digest(
    run_id: str,
    cutoff: datetime,
    source_host: str,
    topic_digests: tuple[str, ...],
    projection_digests: tuple[str, ...],
) -> str:
    """The seal covers the run, the cutoff and the source host as well as the row digests."""
    header = digest_of_digests(
        (
            hashlib.sha256(
                f"{run_id}|{cutoff.isoformat()}|{source_host}".encode()
            ).hexdigest(),
        )
    )
    return digest_of_digests((header, *topic_digests, "|", *projection_digests))


class ModelSnapshotManifest(BaseModel):
    """What a snapshot must hold: the digest of every row of both tables, in order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9T_-]+$")
    cutoff: datetime
    source_host: str = Field(min_length=1)
    topic_digests: tuple[_Sha256Hex, ...]
    projection_digests: tuple[_Sha256Hex, ...]
    manifest_sha256: _Sha256Hex

    def _seal_digest(self) -> str:
        return _manifest_digest(
            self.run_id,
            self.cutoff,
            self.source_host,
            self.topic_digests,
            self.projection_digests,
        )

    @staticmethod
    def seal(
        run_id: str,
        cutoff: datetime,
        source_host: str,
        topic: tuple[ModelLedgerRow, ...],
        projection: tuple[ModelLedgerRow, ...],
    ) -> ModelSnapshotManifest:
        topic_digests = tuple(row.digest for row in topic)
        projection_digests = tuple(row.digest for row in projection)
        return ModelSnapshotManifest(
            run_id=run_id,
            cutoff=cutoff,
            source_host=source_host,
            topic_digests=topic_digests,
            projection_digests=projection_digests,
            manifest_sha256=_manifest_digest(
                run_id, cutoff, source_host, topic_digests, projection_digests
            ),
        )

    def sealed_ok(self) -> bool:
        return self.manifest_sha256 == self._seal_digest()


class ModelSnapshotBundle(BaseModel):
    """A snapshot as read back: the manifest and the rows of the accepted-row topic and the projection."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest: ModelSnapshotManifest
    topic_rows: tuple[ModelLedgerRow, ...]
    projection_rows: tuple[ModelLedgerRow, ...]


class ModelSnapshotStore(BaseModel):
    """Lab storage the snapshots live on: a directory and how many runs it keeps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    directory: str = Field(min_length=1)
    keep: int = Field(ge=1)


class ModelSnapshotSource(BaseModel):
    """The source host and the argument vectors that print its rows as one JSON object per line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    topic: str = Field(min_length=1)
    topic_export_argv: tuple[str, ...] = Field(min_length=1)
    projection_export_argv: tuple[str, ...] = Field(min_length=1)
    export_timeout_seconds: int = Field(ge=1)


class ModelRestoreDrillSettings(BaseModel):
    """The drill: where it runs and how it probes that the source host is unreachable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    #: ``{host}`` and ``{port}`` are replaced; exit 0 means reachable, 1 unreachable, other is an error.
    reachability_argv: tuple[str, ...] = Field(min_length=1)
    probe_timeout_seconds: int = Field(ge=1)
    scratch_table: str = Field(pattern=r"^[a-z_][a-z0-9_]*$")


class ModelSnapshotOverlay(BaseModel):
    """Every deployment fact of the snapshot job and the drill. No key has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: ModelSnapshotSource
    store: ModelSnapshotStore
    drill: ModelRestoreDrillSettings
    #: The variable that holds the bus append command; the drill's STATUS row goes over the bus, never to a file.
    report_append_command_env: str = Field(min_length=1)
    #: The host name the bus append attributes the row to.
    report_host: str = Field(min_length=1)
    report_lane: str = Field(min_length=1)
    report_ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    report_actor: str = Field(min_length=1)


def _utc(value: datetime) -> datetime:
    if value.utcoffset() != timedelta(0):
        raise ValueError("must be timezone-aware UTC")
    return value


class ModelSnapshotRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9T_-]+$")
    started_at: datetime

    _check = field_validator("started_at")(_utc)


class ModelSnapshotResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    outcome: EnumSnapshotOutcome
    detail: str
    topic_rows: int = Field(default=0, ge=0)
    projection_rows: int = Field(default=0, ge=0)
    manifest_sha256: str | None = None
    pruned: tuple[str, ...] = ()
    #: What went wrong after the snapshot was written and read back, e.g. a failed prune.
    warning: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome is EnumSnapshotOutcome.WRITTEN


class ModelDrillRequest(BaseModel):
    """Drill one snapshot; ``run_id`` of ``None`` drills the newest one the store holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9T_-]+$")
    started_at: datetime

    _check = field_validator("started_at")(_utc)


class ModelDrillResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str | None
    outcome: EnumDrillOutcome
    detail: str
    drill_host: str
    source_host: str
    rebuilt_rows: int = Field(default=0, ge=0)
    damaged: tuple[str, ...] = ()
    manifest_sha256: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome is EnumDrillOutcome.PASSED

    def receipt(self) -> str:
        """One line for the ledger: what ran, where, and what it read."""
        return (
            f"ledger restore drill {self.outcome.value} run={self.run_id} "
            f"drill_host={self.drill_host} source_host={self.source_host} "
            f"rebuilt_rows={self.rebuilt_rows} damaged={len(self.damaged)} "
            f"manifest={self.manifest_sha256}; {self.detail}"
        )
