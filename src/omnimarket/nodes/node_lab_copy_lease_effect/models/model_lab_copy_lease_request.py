# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lease command."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelLabCopyLeaseRequest(BaseModel):
    """``run`` judges copies (dry run unless ``execute``); ``renew`` restarts one lease."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["run", "renew"] = "run"
    execute: bool = Field(default=False, description="Write what the pass decided.")
    namespace: str | None = Field(default=None, description="Judge this copy only.")
    holder: str | None = Field(default=None, description="Who the lease is for.")

    @model_validator(mode="after")
    def _renew_names_copy_and_holder(self) -> Self:
        if self.operation == "renew" and not (self.namespace and self.holder):
            raise ValueError("renew needs a namespace and a holder")
        return self
