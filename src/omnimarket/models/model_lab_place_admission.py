# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_lab_place_admission."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumLabPlaceKept(StrEnum):
    """One closed set of the protocol."""

    NONE = "none"
    PASSED = "passed"
    REFUSED_TAKEN = "refused_taken"
    REFUSED_UNKNOWN = "refused_unknown"


class EnumLabPlaceVerdict(StrEnum):
    """One closed set of the protocol."""

    PASS = "pass"
    REFUSE_TAKEN = "refuse_taken"
    REFUSE_UNKNOWN = "refuse_unknown"
    REPEAT = "repeat"
    IGNORE = "ignore"


class ModelNodeLabPlaceAdmissionRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    asks_start_now: bool
    kept: EnumLabPlaceKept
    token_is_this_process: bool
    places_taken: int
    max_units: int
    published: bool
    published_max_units: int
    published_refusal: str


class ModelNodeLabPlaceAdmissionResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumLabPlaceVerdict
