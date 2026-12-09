# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Provenance of task information in Agent Performance Review."""

from enum import StrEnum


class EnumAgentPerformanceReviewSource(StrEnum):
    USER_STATED = "user-stated"
    AGENT_REPORTED = "agent-reported"
    RUNTIME_OBSERVED = "runtime-observed"
    IMPORTED = "imported"
