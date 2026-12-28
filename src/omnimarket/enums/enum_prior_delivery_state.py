# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the shared prior-delivery comparison says about one asked label (OMN-28678)."""

from __future__ import annotations

from enum import StrEnum


class EnumPriorDeliveryState(StrEnum):
    BOUND = "bound"
    NOT_BOUND = "not_bound"
    UNREADABLE = "unreadable"
