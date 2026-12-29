# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request of one reuse search: the part asked for, the list it searches and the stored K."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.function_generation.model_contract import ModelPartSpec
from omnimarket.models.model_contract_list import ModelContractList


class ModelReuseSearchRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    part: ModelPartSpec
    contracts: ModelContractList
    k: int | None = Field(ge=1, description="None says the stored value was unread.")


__all__ = ["ModelReuseSearchRequest"]
