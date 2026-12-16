# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the hygiene refresh does with its pull request."""

from enum import StrEnum


class EnumKbRefreshDecision(StrEnum):
    OPEN_PR = "open_pr"
    ALREADY_OPEN = "already_open"
