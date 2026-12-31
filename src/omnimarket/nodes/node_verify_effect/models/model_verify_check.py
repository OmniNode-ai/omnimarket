# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelVerifyCheck — result of a single verification check.

Related:
    - OMN-7581: migrate node_verify_effect to omnimarket
    - OMN-7575: Build loop migration epic
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.nodes.node_verify_effect.models.enum_verify_check_state import (
    EnumVerifyCheckState,
)


class ModelVerifyCheck(BaseModel):
    """Result of a single verification check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., description="Check name.")
    passed: bool = Field(..., description="Whether the check passed.")
    critical: bool = Field(
        default=True,
        description="Whether failure is critical (blocks loop) or just a warning.",
    )
    message: str = Field(default="", description="Details about the check result.")
    state: EnumVerifyCheckState = Field(
        ..., description="What the check found; passed is true only for PASSED."
    )

    @model_validator(mode="before")
    @classmethod
    def _read_stored_check_without_state(cls, data: object) -> object:
        # A stored check without a state was written by a program that wrote
        # passed=true without looking, so a positive is not believed.
        if not isinstance(data, dict) or "state" in data or "passed" not in data:
            return data
        if data["passed"] is False:
            return {**data, "state": EnumVerifyCheckState.FAILED}
        return {**data, "passed": False, "state": EnumVerifyCheckState.NOT_CHECKED}

    @model_validator(mode="after")
    def _passed_agrees_with_state(self) -> ModelVerifyCheck:
        if self.passed != (self.state is EnumVerifyCheckState.PASSED):
            msg = f"passed must equal state == PASSED (state={self.state.value})"
            raise ValueError(msg)
        return self


__all__: list[str] = ["ModelVerifyCheck"]
