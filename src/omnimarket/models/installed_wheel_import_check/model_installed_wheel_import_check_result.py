# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Verdict of the installed-wheel import check."""

from pydantic import BaseModel, ConfigDict, Field


class ModelWheelImportFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    rule: str = Field(description="wheel-import, bare-import or zero-scan.")
    location: str = Field(description="Module name, or repo-relative path and line.")
    message: str
    blocking: bool = Field(
        default=True,
        description="A non-blocking finding is reported and does not fail the check.",
    )


class ModelInstalledWheelImportCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    modules_checked: int
    findings: tuple[ModelWheelImportFinding, ...] = ()

    @property
    def passed(self) -> bool:
        return not any(f.blocking for f in self.findings)
