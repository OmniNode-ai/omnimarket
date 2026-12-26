# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed settings, manifest and results of the daily settings-store and key-store dumps (OMN-27588).

The overlay names where each database runs and where its dump goes. It holds no login and no password: every
program runs inside the database's own pod over its local socket, with the user and database name the pod's
environment already carries.
"""

from __future__ import annotations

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
)

_Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
# spliced into the dump's arguments and its count query, so nothing but plain identifiers
_QualifiedTable = Annotated[
    str, StringConstraints(pattern=r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
]

#: The stores the daily run must hold a copy of. Each is a required key of the overlay, so none can be left out.
LAB_STORES: tuple[str, ...] = ("settings_store", "key_store_dev", "key_store_stability")
#: The optional SQLite store; declared, it is held to the same rules as the three above.
SQLITE_STORE = "temporal_store"


class EnumStoreOutcome(StrEnum):
    VERIFIED = "store-verified"
    NOT_DECLARED = "store-not-declared"
    REFUSED_SHARED_NODE = "store-refused-shared-node"
    REFUSED_LOW_SPACE = "store-refused-low-space"
    UNREAD = "store-unread"
    DUMP_FAILED = "store-dump-failed"
    TRANSFER_MISMATCH = "store-transfer-mismatch"
    RESTORE_FAILED = "store-restore-failed"
    RESTORE_MISMATCH = "store-restore-mismatch"
    RECIPIENT_UNREADABLE = "store-recipient-unreadable"


class ModelStoreDatabase(BaseModel):
    """One database: the pod that runs it and, when it is not the pod's default, the database name.

    ``tables`` names the ``schema.table`` set that is the store, for a store that shares a database with other data;
    empty means the whole database.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pod: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]*$")
    database: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_-]*$")
    tables: tuple[_QualifiedTable, ...] = ()

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("database") is None:
            data.pop("database", None)
        if not data.get("tables"):
            data.pop("tables", None)
        return data


class ModelSqliteStore(BaseModel):
    """One SQLite database file held by a pod, such as the workflow server's (OMN-18944)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    pod: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]*$")
    container: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]*$")
    # the database file as the pod sees it
    path: str = Field(
        pattern=r"^(/[A-Za-z0-9_][A-Za-z0-9_.-]*|/\.[A-Za-z0-9_][A-Za-z0-9_.-]*)+$"
    )


class ModelDailyStoreDumps(BaseModel):
    """Where the stores run and where their dumps go. No key names a login."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # the kubectl program and its fixed leading arguments, run on ``kubectl_ssh_target`` when one is named
    kubectl_argv: tuple[str, ...] = Field(min_length=1)
    kubectl_ssh_target: str | None = Field(default=None, min_length=1)
    namespace: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    # the second lab host: it must not be the node that runs a store's pod
    ssh_target: str = Field(min_length=1)
    directory: str = Field(min_length=1)
    keep: int = Field(ge=1)
    min_free_bytes: int = Field(ge=1)
    drill_image: str = Field(min_length=1)
    drill_memory_limit: str = Field(pattern=r"^[0-9]+(Ki|Mi|Gi)$")
    timeout_seconds: int = Field(ge=1)
    settings_store: ModelStoreDatabase
    key_store_dev: ModelStoreDatabase
    key_store_stability: ModelStoreDatabase
    # optional: absent, only the three Postgres stores are copied and judged
    temporal_store: ModelSqliteStore | None = None
    # a public certificate file on the host that runs the unit (OMN-27588 AC11). Declared, every store copy is
    # encrypted to it in the stream; the private half is never on a lab host. Absent, copies are stored as dumped.
    recipient_certificate: str | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_store(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("temporal_store") is None:
            data.pop("temporal_store", None)
        if data.get("recipient_certificate") is None:
            data.pop("recipient_certificate", None)
        return data

    def declared_stores(self) -> tuple[str, ...]:
        """Every store the daily run copies and the freshness check judges."""
        if self.temporal_store is None:
            return LAB_STORES
        return (*LAB_STORES, SQLITE_STORE)

    @field_validator("directory")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not PurePosixPath(value).is_absolute():
            raise ValueError("store directory must be an absolute path")
        return value

    @field_validator("recipient_certificate")
    @classmethod
    def _absolute_certificate(cls, value: str | None) -> str | None:
        if value is not None and not PurePosixPath(value).is_absolute():
            raise ValueError("recipient_certificate must be an absolute path")
        return value

    def database(self, store: str) -> ModelStoreDatabase:
        if store not in LAB_STORES:
            raise ValueError("not a declared store")
        found: ModelStoreDatabase = getattr(self, store)
        return found


class ModelStoreTableCount(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    table: str = Field(min_length=1)
    row_count: int = Field(ge=0)


class ModelStoreManifest(BaseModel):
    """What one dump must hold: row counts read in the same database snapshot the dump was cut from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store: str
    run_id: str = Field(pattern=r"^[0-9]{8}T[0-9]{6}Z$")
    tables: tuple[ModelStoreTableCount, ...] = Field(min_length=1)
    dump_sha256: _Sha256Hex
    # of the file as stored: for an encrypted copy, of the encrypted file
    dump_bytes: int = Field(ge=1)
    # the certificate an encrypted copy was made for, by its sha256 fingerprint
    recipient_sha256: _Sha256Hex | None = None

    @model_serializer(mode="wrap")
    def _omit_plain(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("recipient_sha256") is None:
            data.pop("recipient_sha256", None)
        return data


class ModelStoreResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    store: str
    outcome: EnumStoreOutcome
    detail: str
    tables: int = Field(default=0, ge=0)
    rows: int = Field(default=0, ge=0)
    # true only for a verified copy that is stored encrypted
    encrypted: bool = False

    @property
    def ok(self) -> bool:
        return self.outcome is EnumStoreOutcome.VERIFIED


class ModelStoreSnapshotResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    stores: tuple[ModelStoreResult, ...]

    @property
    def ok(self) -> bool:
        names = tuple(s.store for s in self.stores)
        return names[: len(LAB_STORES)] == LAB_STORES and all(s.ok for s in self.stores)

    @property
    def alert(self) -> bool:
        """Every store that did not end verified raises the alert."""
        return not self.ok


def find_count_mismatches(
    manifest: tuple[ModelStoreTableCount, ...],
    restored: tuple[ModelStoreTableCount, ...],
) -> tuple[str, ...]:
    """Name every table whose restored row count differs from the manifest; empty means equal. Counts only."""
    held = {t.table: t.row_count for t in restored}
    problems = [
        f"{t.table}: {held.get(t.table, 'absent')} rows restored, manifest {t.row_count}"
        for t in manifest
        if held.get(t.table) != t.row_count
    ]
    extra = sorted(set(held) - {t.table for t in manifest})
    if extra:
        problems.append(f"restored tables not in the manifest: {len(extra)}")
    return tuple(problems)
