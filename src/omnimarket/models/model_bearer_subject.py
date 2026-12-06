# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verified Keycloak subject a first sign-in presents; it holds no tenant yet."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelBearerSubject(BaseModel):
    """Claims of a verified bearer token that the tenant is derived from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sub: str = Field(..., min_length=1)
    email: str = ""
    email_verified: bool = False


__all__: list[str] = ["ModelBearerSubject"]
