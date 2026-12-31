# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The wire of the fill's work-queue rows: a read of named keys, or one conditional row write (OMN-25590)."""

from __future__ import annotations

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: Only the work queue's rows travel on this wire.
QUEUE_ROW_PREFIX = "workqueue:"


class ModelQueueRow(BaseModel):
    """One stored row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    payload: str
    version: int


class ModelQueueRowWrite(BaseModel):
    """A write that lands only when the stored version is ``expected_version`` (0: no row)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    expected_version: int = Field(ge=0)
    new_version: int = Field(ge=1)
    payload: str


class ModelFloorFillQueueRowsRequest(BaseModel):
    """Either the keys to read or one row to write."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: UUID
    read_keys: tuple[str, ...] = ()
    write: ModelQueueRowWrite | None = None

    @model_validator(mode="after")
    def _one_operation_on_queue_keys(self) -> Self:
        if bool(self.read_keys) == (self.write is not None):
            raise ValueError("name keys to read or one row to write, not both")
        keys = self.read_keys if self.write is None else (self.write.key,)
        if not all(key.startswith(QUEUE_ROW_PREFIX) for key in keys):
            raise ValueError(f"every key starts with {QUEUE_ROW_PREFIX}")
        return self


class ModelFloorFillQueueRowsResult(BaseModel):
    """The rows read, the count stored and the store's refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: UUID
    rows: tuple[ModelQueueRow, ...] = ()
    written: int = 0
    error: str = ""


class ModelFloorFillStoreSection(BaseModel):
    """The keys of the fill's ``floor_fill_live`` section that name its store. The section's other keys are the fill's."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    store_dsn_env: str = Field(min_length=1)
    store_schema_name: str = Field(min_length=1)
    store_table_name: str = Field(min_length=1)
    store_connect_timeout_seconds: int = Field(gt=0)


class ModelFloorFillStoreRecord(BaseModel):
    """The fill's settings record, read for its store alone."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    floor_fill_live: ModelFloorFillStoreSection


class ModelFloorFillQueueRowsSendSettings(BaseModel):
    """The settings record of a host that sends its queue rows over the bus."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: How long one row waits for its answer before the caller is told to re-send.
    answer_timeout_seconds: float = Field(gt=0)


__all__: list[str] = [
    "QUEUE_ROW_PREFIX",
    "ModelFloorFillQueueRowsRequest",
    "ModelFloorFillQueueRowsResult",
    "ModelFloorFillQueueRowsSendSettings",
    "ModelFloorFillStoreRecord",
    "ModelFloorFillStoreSection",
    "ModelQueueRow",
    "ModelQueueRowWrite",
]
