# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three classes of the red-check decision-model trial, shared by its export, serving and scoring nodes."""

from __future__ import annotations

from enum import StrEnum


class EnumCiRedTrialClass(StrEnum):
    SHARED_CAUSE = "shared_cause"
    FLAKY_OR_BASE = "flaky_or_base"
    REAL_FAILURE = "real_failure"


__all__: list[str] = ["EnumCiRedTrialClass"]
