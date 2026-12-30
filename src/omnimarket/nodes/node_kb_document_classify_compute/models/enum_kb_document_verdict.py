# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Verdict of one knowledge base document against live code and rulings."""

from enum import StrEnum


class EnumKbDocumentVerdict(StrEnum):
    CURRENT = "current"
    OUTDATED = "outdated"
    RETIRED = "retired"
