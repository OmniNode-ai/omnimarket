# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How much of a changed-file list GitHub returns (OMN-18257).

Read from the contract's ``lab_parity`` block. Where a repository keeps its
manifest is a deployment value and lives in the node's overlay.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field


class ModelRepoWriteLabParity(BaseModel):
    """The limits past which a changed-file list counts as cut short."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    compare_files: int = Field(gt=0)
    pull_files: int = Field(gt=0)
    pull_file_pages: int = Field(gt=0)

    @classmethod
    def from_contract(cls, contract_path: Path) -> ModelRepoWriteLabParity:
        raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("lab_parity"), dict):
            raise ValueError(f"{contract_path} declares no lab_parity block")
        return cls.model_validate(raw["lab_parity"])


__all__: list[str] = ["ModelRepoWriteLabParity"]
