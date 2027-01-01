# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared tables, their writers, what was observed and the finding (OMN-19513)."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.nodes.node_projection_freshness_alert_effect.models.enum_freshness_state import (
    EnumFreshnessState,
)

_IDENTIFIER = r"^[a-z_][a-z0-9_]*$"


class ModelTableSilenceCheckConfig(BaseModel):
    """Contract data: which record to read and which database applies."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    settings_overlay_id: str = Field(..., pattern=_IDENTIFIER)
    database_ref: str = Field(..., pattern=_IDENTIFIER)
    writer_group_name: str = Field(..., pattern=r"^[a-z0-9.-]*\{writer\}[a-z0-9.-]*$")


class ModelTableSilenceSettings(BaseModel):
    """Limits held in the settings store only; there are no defaults."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    max_silence_seconds: int = Field(..., gt=0, strict=True)
    read_timeout_seconds: int = Field(..., gt=0, strict=True)


class ModelTableWriter(BaseModel):
    """One node contract that declares a write for a table."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    node: str
    consumer_names: tuple[str, ...]
    owing_topics: tuple[str, ...]


class ModelDeclaredTable(BaseModel):
    """A written relation with the contracts that declare it and owe its rows.

    A writer with no subscribed topic (a node run on demand) owes no row, so it is
    left out of a table that another writer owes; a table that has only such
    writers keeps them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    database_ref: str
    schema_name: str
    table_name: str
    writers: tuple[ModelTableWriter, ...]
    written_at_column: str | None = None
    declaration_error: str | None = None

    @field_validator("writers")
    @classmethod
    def _owing_writers(
        cls, writers: tuple[ModelTableWriter, ...]
    ) -> tuple[ModelTableWriter, ...]:
        return tuple(w for w in writers if w.owing_topics) or writers

    @property
    def relation(self) -> str:
        return f"{self.schema_name}.{self.table_name}"


class ModelBrokerDemand(BaseModel):
    """Records per topic inside the window, and consumer groups that have members."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    records_by_topic: dict[str, int]
    live_groups: tuple[str, ...]


class ModelTableSilenceVerdict(BaseModel):
    """One declared table's finding; unobserved values remain None."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    relation: str
    writers: tuple[str, ...]
    state: EnumFreshnessState
    last_write_at: datetime | None = None
    records_received: int | None = None
    writer_consuming: bool | None = None
    error: str | None = None


class ModelTableGrading(BaseModel):
    """One tick's findings and the settings they were graded under, if read."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    verdicts: tuple[ModelTableSilenceVerdict, ...]
    settings: ModelTableSilenceSettings | None
