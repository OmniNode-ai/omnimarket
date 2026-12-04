# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Steps and totals of the principal grant audit handler (OMN-21622)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelPrincipalGrantAuditPrincipal(BaseModel):
    """One principal's expected versus live grant counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    principal: str
    expected: int
    live: int
    missing: int
    extra: int


class ModelPrincipalGrantAuditStep(BaseModel):
    """One subprocess call: its step name, argv, exit code and the last line it printed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: str
    argv: tuple[str, ...]
    exit_code: int
    detail: str = ""


class ModelPrincipalGrantAuditResult(BaseModel):
    """What the audit found. status is ok, drift, audit_error, container_unreadable or dry_run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str
    exit_code: int
    principals: tuple[ModelPrincipalGrantAuditPrincipal, ...] = ()
    missing_lines: tuple[str, ...] = ()
    extra_lines: tuple[str, ...] = ()
    steps: tuple[ModelPrincipalGrantAuditStep, ...] = ()
    errors: tuple[str, ...] = ()

    def line(self) -> str:
        return (
            f"principals={len(self.principals)} "
            f"missing={len(self.missing_lines)} "
            f"extra={len(self.extra_lines)} "
            f"status={self.status}"
        )
