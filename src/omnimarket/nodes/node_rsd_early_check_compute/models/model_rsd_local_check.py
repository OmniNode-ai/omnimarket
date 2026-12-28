# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the three local checks say about one recorded contract file (OMN-28584)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict


class EnumLocalCheck(StrEnum):
    LOCAL_SCOPE = "local_scope"
    LOCAL_EVIDENCE = "local_evidence"
    BASE_CONTROL = "base_control"


class EnumLocalCode(StrEnum):
    UNREADABLE = "UNREADABLE"
    ID_MISMATCH = "ID_MISMATCH"
    LIVE_SCOPE_UNKNOWN = "LIVE_SCOPE_UNKNOWN"
    BAD_LABEL = "BAD_LABEL"
    DUPLICATE_SCOPE = "DUPLICATE_SCOPE"
    DISTINCT_SCOPE = "DISTINCT_SCOPE"
    BAD_BIND_LABEL = "BAD_BIND_LABEL"
    FORBIDDEN_BIND_KIND = "FORBIDDEN_BIND_KIND"
    BAD_CARRY_LABEL = "BAD_CARRY_LABEL"
    UNBOUND = "UNBOUND"
    ALL_REFERENCED = "ALL_REFERENCED"
    COVERAGE_UNKNOWN = "COVERAGE_UNKNOWN"
    NO_ITEMS = "NO_ITEMS"
    INTEGRATED_FLAG_MISSING = "INTEGRATED_FLAG_MISSING"
    INTEGRATION_LINK = "INTEGRATION_LINK"
    NO_INTEGRATION_LINK = "NO_INTEGRATION_LINK"
    REPLAY_UNAVAILABLE = "REPLAY_UNAVAILABLE"


class ModelLocalItem(BaseModel):
    """One evidence item as projected. ``binds_ac`` is null only when the key was omitted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    binds_ac: tuple[str, ...] | None = None
    delivered_by: tuple[str, ...] = ()
    check_types: tuple[str, ...] = ()


class ModelLocalFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check: EnumLocalCheck
    codes: tuple[EnumLocalCode, ...]


class ModelLocalCheckResult(BaseModel):
    """One finding per check, and where the input came from. Authority is never claimed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    commit: str
    sha256: str | None
    authority: Literal["unknown"] = "unknown"
    items: tuple[ModelLocalItem, ...] = ()
    findings: tuple[ModelLocalFinding, ...]
