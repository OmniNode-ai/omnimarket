# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request: the host's bootstrap inputs (parsed bootstrap file plus the three login names) and whether to only render."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSettingsStoreAclApplyRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bootstrap: dict[str, str] = Field(
        description="Input name to value; names only of the contract's bootstrap_inputs."
    )
    dry_run: bool = False
