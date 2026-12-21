# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Wire models for a declared secret-store file, which may hold several lines."""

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


class ModelSecretFileBinding(BaseModel):
    """One entry of the contract's secret_files section."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    folder: str
    key: str
    encoding: Literal["raw", "base64"]
    home_relative_path: str


def load_secret_file_bindings(
    contract_path: Path,
) -> Mapping[str, ModelSecretFileBinding]:
    """Read the declared bindings from a contract file the caller names."""
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return TypeAdapter(dict[str, ModelSecretFileBinding]).validate_python(
        contract["secret_files"]
    )


class ModelSecretFileRequest(BaseModel):
    """Select one binding of the contract's secret_files section by its id."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    operation: Literal["write_secret_file"] = "write_secret_file"
    binding: str = Field(min_length=1)
    correlation_id: UUID | None = None


class ModelSecretFileResult(BaseModel):
    """A whole-file write outcome and the one reading of the stored value."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["written", "refused", "missing", "failed"]
    secret: ModelSecretEnvFileReading | None = None
    correlation_id: UUID | None = None

    @property
    def ok(self) -> bool:
        return self.status == "written"
