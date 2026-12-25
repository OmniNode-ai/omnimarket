# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the lab-fill unit's settable work sources through (OMN-27693).

Three keys are settable: ``operator_id`` (whose assigned tickets the fill may work), ``work_sources.integration_rows`` (the floor_integration_rows snapshot topic, its age bound and
read window) and the removal of ``work_sources.integration_ledger`` (set to null). The tick lays both over the overlay
file's ``work_sources``; the unit's other facts stay in the file. No value is a secret.

The store's record is either those keys alone (the first record a set creates) or the unit's whole overlay, which the
loader publishes from the overlay home (OMN-19998). A whole overlay is checked by the unit's own overlay model and then
read as the two settable keys, so a set is admitted on it and the tick can read it. The home's declared ledger source in
such a record is no removal; only null removes it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_tick_overlay import (
    ModelLabFillTickOverlay,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_work_sources import (
    ModelLabFillProjectionSource,
)

# The tick decodes json['row'] {key, as_of, title} from this topic (handlers/floor_projection/integration_rows.py);
# the floor-integration topic carries {as_of, origin, readings}, which the tick cannot read.
_ROWS_TOPIC = "onex.snapshot.projection.floor-integration-rows.v1"  # onex-topic-allow: the one topic the tick decodes rows from


class ModelLabFillWorkSourcesSetting(BaseModel):
    """The work-source keys the store may hold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    integration_rows: ModelLabFillProjectionSource | None = None
    # Only null: the ledger file of one host is retired, so the store can remove it and never declare it.
    integration_ledger: None = None

    @field_validator("integration_rows")
    @classmethod
    def _rows_topic_is_the_rows_topic(
        cls, value: ModelLabFillProjectionSource | None
    ) -> ModelLabFillProjectionSource | None:
        if value is not None and value.topic != _ROWS_TOPIC:
            raise ValueError(
                f"integration_rows.topic must be the rows topic {_ROWS_TOPIC}, got {value.topic}"
            )
        return value


class ModelLabFillSettingsOverlay(BaseModel):
    """What the store holds of node_lab_fill_effect."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    # Who the fill works for, in the form the ticket read answers an assignee (OMN-19998). Not a secret, and the deployment's
    # own, so no code or contract holds one.
    operator_id: str | None = Field(default=None, min_length=1)
    work_sources: ModelLabFillWorkSourcesSetting = Field(
        default_factory=ModelLabFillWorkSourcesSetting
    )

    @model_validator(mode="before")
    @classmethod
    def _a_whole_overlay_is_read_as_its_settable_keys(cls, data: object) -> object:
        if not isinstance(data, dict) or set(data) <= set(cls.model_fields):
            return data
        document = ModelLabFillTickOverlay.model_validate(data)
        whole = document.work_sources
        settable: dict[str, object] = {}
        if whole is not None:
            if "integration_rows" in whole.model_fields_set:
                settable["integration_rows"] = whole.integration_rows
            if (
                "integration_ledger" in whole.model_fields_set
                and whole.integration_ledger is None
            ):
                settable["integration_ledger"] = None
        return {
            "work_sources": settable,
            "operator_id": document.operator_id or None,
        }


__all__: list[str] = [
    "ModelLabFillSettingsOverlay",
    "ModelLabFillWorkSourcesSetting",
]
