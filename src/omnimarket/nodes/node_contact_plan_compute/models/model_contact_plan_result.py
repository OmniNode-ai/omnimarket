# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Result of the contact plan."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelContactPlanRow(BaseModel):
    """What would be written for one address. Empty ``firstname`` or ``lastname`` is not written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    email: str
    action: Literal["create", "fill", "unchanged"]
    contact_id: str = ""
    firstname: str = ""
    lastname: str = ""


class ModelContactPlanResult(BaseModel):
    """Rows sorted by address and the fingerprint of exactly those rows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["planned", "not_read"]
    rows: tuple[ModelContactPlanRow, ...] = ()
    list_sha256: str = ""
