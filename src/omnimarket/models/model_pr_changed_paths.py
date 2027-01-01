# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""All changed filenames for one pinned comparison or a named refusal."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelPrChangedPathsResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["pr_changed_paths"] = "pr_changed_paths"
    repo: str
    pr_number: int = Field(gt=0)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    base_ref: str = Field(min_length=1)
    base_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    total_count: int | None = Field(default=None, ge=0)
    paths: tuple[str, ...] = ()
    refusal: Literal["subject_changed", "subject_unread", "paths_incomplete"] | None = (
        None
    )

    @model_validator(mode="after")
    def complete_or_refused(self) -> "ModelPrChangedPathsResult":
        if self.refusal:
            if self.paths or self.total_count is not None or self.base_sha is not None:
                raise ValueError("refused comparison cannot carry results")
        elif (
            self.base_sha is None
            or len(self.paths) != self.total_count
            or len(set(self.paths)) != len(self.paths)
            or any(not p for p in self.paths)
        ):
            raise ValueError("changed path list must be whole")
        return self
