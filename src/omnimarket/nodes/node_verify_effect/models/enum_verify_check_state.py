# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EnumVerifyCheckState — what one verification check found."""

from __future__ import annotations

from enum import StrEnum


class EnumVerifyCheckState(StrEnum):
    """Outcome of one verification check. Only PASSED says healthy."""

    PASSED = "passed"
    FAILED = "failed"
    NOT_CHECKED = "not_checked"
    ERROR = "error"


__all__: list[str] = ["EnumVerifyCheckState"]
