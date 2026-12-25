# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed settings, manifest and results of the daily work-ledger database snapshot (OMN-27588).

The overlay holds host names and the name of the environment variable that carries the database login, never
the login: the unit's ``store_environment`` fills that variable from the settings store at start, and the dump
streams from the database over the network to the store host over ssh (OMN-24239: the database is a lab
Kubernetes pod, no container on a database host).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)

from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    ModelDailyStoreDumps,
)

_Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
KUBECTL_ENGINE = "kubectl"
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")

#: The ledger tables the snapshot holds, each with the SQL that names its newest row. The key of a
#: table's newest row is the last row in the table's own order; the count is of the whole table.
LEDGER_TABLES: tuple[tuple[str, str, str], ...] = (
    ("work_ledger_rows", "projected_at, row_id", "row_id"),
    ("work_ledger_state", "entity_key", "entity_key"),
    (
        "ledger_line_citation",
        "ledger_id, file_key, generation, line_no",
        "ledger_id || '#' || file_key || '#' || generation || '#' || line_no",
    ),
    ("work_ledger_seq_conflicts", "recorded_at, row_id", "row_id"),
    (
        "work_ledger_latest",
        "subject_kind, subject, row_type",
        "subject_kind || '#' || subject || '#' || row_type",
    ),
)


class EnumDailyOutcome(StrEnum):
    VERIFIED = "snapshot-verified"
    REFUSED_SAME_HOST = "refused-same-host"
    REFUSED_LOW_SPACE = "refused-low-space"
    DUMP_FAILED = "dump-failed"
    TRANSFER_MISMATCH = "transfer-mismatch"
    RESTORE_FAILED = "restore-failed"
    RESTORE_MISMATCH = "restore-mismatch"
    REPLICA_FAILED = "replica-failed"
    REPLICA_MISMATCH = "replica-mismatch"


class EnumFreshnessOutcome(StrEnum):
    FRESH = "copy-fresh"
    STALE = "copy-stale"
    NONE_VERIFIED = "copy-none-verified"
    # A store's state when the overlay declares no stores; no copy of it can exist.
    NOT_DECLARED = "store-not-declared"
    # The ledger's copy is fresh and at least one store's is not.
    STORES_STALE = "stores-stale"
    # A lane pod holds a database that is in neither the copy list nor the throwaway list.
    UNLISTED = "store-unlisted"


class ModelDailySource(BaseModel):
    """The database the dump is cut from, reached over the network with a login the settings store holds.

    ``host`` is the database host's address: the same-host refusals compare it with the store and replica hosts, and the
    dump refuses a login whose own host differs from it. ``dsn_env`` names the process environment variable that
    carries the database URL (user, password, host, port and database). The unit's ``store_environment`` fills it from
    a settings-store key at start, so this overlay names a variable and holds no login and no password.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    dsn_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    schema_name: str = Field(pattern=r"^[a-z_][a-z0-9_]*$")
    timeout_seconds: int = Field(ge=1)


class ModelDailyStore(BaseModel):
    """Where the dumps live: an ssh destination that is not the database host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ssh_target: str = Field(min_length=1)
    directory: str = Field(min_length=1)
    keep: int = Field(ge=1)
    min_free_bytes: int = Field(ge=1)
    drill_image: str = Field(min_length=1)
    drill_memory_limit: str = Field(min_length=1)
    drill_timeout_seconds: int = Field(ge=1)
    scratch_database: str = Field(pattern=r"^[a-z_][a-z0-9_]*$")

    @field_validator("directory")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not PurePosixPath(value).is_absolute():
            raise ValueError("store directory must be an absolute path")
        return value


class ModelDailyReplica(BaseModel):
    """The second copy: an ssh destination that is neither the database host nor the first store host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ssh_target: str = Field(min_length=1)
    directory: str = Field(min_length=1)
    keep: int = Field(ge=1)
    min_free_bytes: int = Field(ge=1)

    @field_validator("directory")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not PurePosixPath(value).is_absolute():
            raise ValueError("replica directory must be an absolute path")
        return value


class ModelDailyReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    append_argv: tuple[str, ...] = Field(min_length=1)
    lane: str = Field(min_length=1)
    actor: str = Field(min_length=1)


class ModelDailyKubernetes(BaseModel):
    """Where the restore drill runs when the engine is kubectl: the lab wrapper and a namespace.

    The wrapper is a program name on the store host; it holds the cluster login itself, so no credential
    is named here. The dump never uses it: it reaches the database over the network.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    wrapper: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    namespace: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")


class ModelDailyOverlay(BaseModel):
    """Every deployment fact of the daily snapshot. No key has a default and none is a password."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: ModelDailySource
    store: ModelDailyStore
    replica: ModelDailyReplica
    report: ModelDailyReport
    # A verified copy older than this is stale and raises the alert (the ticket's bar is 26 hours).
    freshness_max_age_hours: int = Field(ge=1)
    # The program that starts the scratch restore container on the store host is a deployment fact, like the host names.
    container_engine: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    # Required when the engine is kubectl: the restore drill runs through this wrapper.
    kubernetes: ModelDailyKubernetes | None = None
    timeout_seconds: int = Field(ge=1)
    # OMN-27588 AC4: the settings store and both key stores. A run without this part raises the alert.
    stores: ModelDailyStoreDumps | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_parts(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """An overlay without ``kubernetes`` or ``stores`` serialises as it did before they existed."""
        data: dict[str, Any] = handler(self)
        for key in ("kubernetes", "stores"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    @model_validator(mode="after")
    def _kubectl_names_its_target(self) -> ModelDailyOverlay:
        if self.container_engine == KUBECTL_ENGINE and self.kubernetes is None:
            raise ValueError("a kubectl engine needs the kubernetes namespace")
        return self


class ModelTableFacts(BaseModel):
    """What one table holds: its row count and the key of its newest row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    table: str
    row_count: int = Field(ge=0)
    newest: str

    @field_validator("table")
    @classmethod
    def _plain(cls, value: str) -> str:
        if not _IDENT.match(value):
            raise ValueError("table is not a plain identifier")
        return value


class ModelDailyManifest(BaseModel):
    """What the dump must hold: facts per table read in the same database snapshot the dump was cut from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(pattern=r"^[0-9]{8}T[0-9]{6}Z$")
    tables: tuple[ModelTableFacts, ...] = Field(min_length=1)
    dump_sha256: _Sha256Hex
    dump_bytes: int = Field(ge=1)


def find_mismatches(
    manifest: tuple[ModelTableFacts, ...], restored: tuple[ModelTableFacts, ...]
) -> tuple[str, ...]:
    """Name every table whose restored count or newest row differs from the manifest; empty means equal."""
    held = {facts.table: facts for facts in restored}
    problems: list[str] = []
    for want in manifest:
        got = held.get(want.table)
        if got is None:
            problems.append(f"{want.table}: not in the restored copy")
            continue
        if got.row_count != want.row_count:
            problems.append(
                f"{want.table}: {got.row_count} rows restored, manifest {want.row_count}"
            )
        if got.newest != want.newest:
            problems.append(
                f"{want.table}: newest row {got.newest!r} restored, manifest {want.newest!r}"
            )
    extra = sorted(set(held) - {want.table for want in manifest})
    if extra:
        problems.append(f"restored tables not in the manifest: {extra}")
    return tuple(problems)


class ModelDailyRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(pattern=r"^[0-9]{8}T[0-9]{6}Z$")
    started_at: datetime

    @field_validator("started_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        if value.utcoffset() != timedelta(0):
            raise ValueError("started_at must be timezone-aware UTC")
        return value


class ModelDailyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    outcome: EnumDailyOutcome
    detail: str
    manifest: ModelDailyManifest | None = None
    restored: tuple[ModelTableFacts, ...] = ()
    mismatches: tuple[str, ...] = ()
    pruned: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.outcome is EnumDailyOutcome.VERIFIED

    @property
    def alert(self) -> bool:
        """Any run that did not end verified raises the alert; a quiet failure is the worse one."""
        return not self.ok


class ModelFreshnessRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: datetime

    @field_validator("now")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        if value.utcoffset() != timedelta(0):
            raise ValueError("now must be timezone-aware UTC")
        return value


class ModelStoreFreshness(BaseModel):
    """What the freshness pass read for one store's newest verified copy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store: str
    outcome: EnumFreshnessOutcome
    newest_verified: str | None


class ModelFreshnessResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumFreshnessOutcome
    newest_verified: str | None
    age_seconds: int | None
    detail: str
    stores: tuple[ModelStoreFreshness, ...] = ()

    @property
    def alert(self) -> bool:
        return self.outcome is not EnumFreshnessOutcome.FRESH
