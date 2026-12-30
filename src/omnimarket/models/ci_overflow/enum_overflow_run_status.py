# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumOverflowRunStatus of the CI overflow reducer."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumOverflowRunStatus(StrEnum):
    """What one outside run shows."""

    QUEUED = "queued"
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    FAILURE = "failure"
    NO_RESULT = "no_result"


__all__ = ["EnumOverflowRunStatus"]
