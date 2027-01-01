# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declared tables, their writers, what was observed and the finding (OMN-19513)."""

from datetime import datetime

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
)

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
    on_request: bool = False

    @field_validator("on_request", mode="before")
    @classmethod
    def _read_declaration(cls, dispatch: object, info: ValidationInfo) -> bool:
        """True only for a writer owing no topic whose contract block
        ``runtime_dispatch.on_demand`` names a command and an owner."""
        run = dispatch.get("on_demand") if isinstance(dispatch, dict) else None
        return bool(
            not info.data.get("owing_topics")
            and isinstance(run, dict)
            and run.get("command")
            and run.get("owner")
        )


class ModelDeclaredTable(BaseModel):
    """A written relation with every contract that declares it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    database_ref: str
    schema_name: str
    table_name: str
    writers: tuple[ModelTableWriter, ...]
    written_at_column: str | None = None
    declaration_error: str | None = None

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
