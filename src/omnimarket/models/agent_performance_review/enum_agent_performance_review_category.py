# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Task categories for Agent Performance Review."""

from enum import StrEnum


class EnumAgentPerformanceReviewCategory(StrEnum):
    CODING = "coding"
    WRITING = "writing"
    RESEARCH = "research"
    OTHER = "other"
