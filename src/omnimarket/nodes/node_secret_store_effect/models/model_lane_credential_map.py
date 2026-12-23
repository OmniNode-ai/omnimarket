# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Wire models for a lane credential map: one bus login per credential ref (OMN-24239)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from omnimarket.nodes.node_secret_store_effect.models.model_secret_env_file import (
    ModelSecretEnvFileReading,
)


class ModelLaneCredentialMapBinding(BaseModel):
    """One entry of the contract's lane_credential_maps section."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    setting: str
    folder: str
    home_relative_path: str


class ModelLaneCredentialNames(BaseModel):
    """The two stored names of one credential ref, as the consumer's setting gives them."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    username: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    password: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


class ModelLaneCredentialNamesSetting(BaseModel):
    """The one section of the consumer's setting this node reads; the others are the consumer's."""

    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    lane_credential_names: dict[str, ModelLaneCredentialNames] = Field(min_length=1)


def load_lane_credential_map_bindings(
    contract_path: Path,
) -> Mapping[str, ModelLaneCredentialMapBinding]:
    """Read the declared bindings from a contract file the caller names."""
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return TypeAdapter(dict[str, ModelLaneCredentialMapBinding]).validate_python(
        contract["lane_credential_maps"]
    )


class ModelLaneCredentialMapRequest(BaseModel):
    """Select one binding of the contract's lane_credential_maps section by its id."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    operation: Literal["write_lane_credential_map"] = "write_lane_credential_map"
    binding: str = Field(min_length=1)
    correlation_id: UUID | None = None


class ModelLaneCredentialMapResult(BaseModel):
    """A whole-file write outcome: the refs written and a reading of each stored name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["written", "refused", "missing", "failed"]
    credential_refs: tuple[str, ...] = ()
    secrets: tuple[ModelSecretEnvFileReading, ...] = ()
    correlation_id: UUID | None = None

    @property
    def ok(self) -> bool:
        return self.status == "written"
