# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tenant identity models shared by the gateway doors."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelVerifiedClaims(BaseModel):
    """What a verified token says; the tenant comes from here only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str
    tenant_slug: str
    subject: str
    issuer: str
    expires_at_epoch: int


class ModelTenantBinding(BaseModel):
    """One registry row: a tenant id bound to one slug for good."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str = Field(min_length=1)
    tenant_slug: str = Field(min_length=1)
    status: Literal["active", "retired"] = "active"
