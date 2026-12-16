# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the host credential drift read: reference names only, never a value."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumCredentialDriftVerdict(StrEnum):
    WORKING = "working"
    NOT_WORKING = "not_working"


class ModelCredentialDriftCommand(BaseModel):
    """One host's declared local credential references and the ``cred_localinstall_`` refs measured there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    declared_host: str = Field(min_length=1)
    measured_host: str = Field(min_length=1)
    declared_local_refs: tuple[str, ...] = Field(
        default=(),
        description="Local install row references the settings store declares for this host.",
    )
    measured_local_refs: tuple[str, ...] = Field(
        description="Local install row references read from the host's delegation database (names only).",
    )


class ModelCredentialRowFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    secret_ref: str = Field(min_length=1)
    detail: str


class ModelCredentialDriftResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    host: str
    verdict: EnumCredentialDriftVerdict
    findings: tuple[ModelCredentialRowFinding, ...]
