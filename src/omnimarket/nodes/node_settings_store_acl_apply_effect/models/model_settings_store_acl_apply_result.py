# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The result names logins only; it has no field that can hold a password."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelSettingsStoreAclApplyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    applied: tuple[str, ...]
    would_apply: tuple[str, ...] = ()
