# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's record of node_lab_work_unit_effect (OMN-28167)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

NODE_NAME = "node_lab_work_unit_effect"


class ModelLabWorkSettings(BaseModel):
    """What the store holds for a lab work unit. A key the record does not hold limits nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The most file entries the temp folder of one test run may hold.
    file_entry_budget: int | None = Field(default=None, gt=0, strict=True)


__all__ = ["NODE_NAME", "ModelLabWorkSettings"]
