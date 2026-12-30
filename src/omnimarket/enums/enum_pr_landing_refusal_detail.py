# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed detail beside a withheld reason of a landing write (OMN-20866).

The detail travels after the reason code as ``<reason>: <detail>`` and is read
back by the workflow, which drops a detail it does not know.
"""

from __future__ import annotations

from enum import StrEnum

from omnimarket.enums.enum_pr_landing_withheld_reason import (
    EnumPrLandingWithheldReason,
)


class EnumPrLandingRefusalDetail(StrEnum):
    """Why a goal is unknown or unreadable, or why this dispatch may not write."""

    # goal_unknown
    JUDGMENT_MISSING = "judgment_missing"
    OTHER_SUBJECT = "other_subject"
    OTHER_HEAD = "other_head"
    FROM_FUTURE = "from_future"
    TOO_OLD = "too_old"
    # goal_unreadable
    READ_FAILED = "read_failed"
    ROW_MISSING = "row_missing"
    AGE_LIMIT_UNREAD = "age_limit_unread"
    # mutation_not_authorized
    DISPATCH_NOT_OWNED = "dispatch_not_owned"
    BINDING_MISSING = "binding_missing"
    SEND_UNCERTAIN = "send_uncertain"
    ROW_MOVED = "row_moved"
    PENDING_IDENTITY_CHANGED = "pending_identity_changed"


def is_known_refusal(text: str) -> bool:
    """Whether a refused write's text is a known reason and, if any, a known detail."""
    reason, separator, detail = text.partition(": ")
    return reason in EnumPrLandingWithheldReason and (
        not separator or detail in EnumPrLandingRefusalDetail
    )


__all__: list[str] = ["EnumPrLandingRefusalDetail", "is_known_refusal"]
