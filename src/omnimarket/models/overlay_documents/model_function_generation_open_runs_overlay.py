# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored settings of the search for open generation runs (OMN-28637)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelFunctionGenerationOpenRunsOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    page_size: int = Field(ge=1)
    #: Where the address of the database that holds the stored runs is found; never the address.
    database_url_secret_ref: str = Field(pattern=r"^(env|settings):[A-Za-z0-9_]+$")


__all__ = ["ModelFunctionGenerationOpenRunsOverlay"]
