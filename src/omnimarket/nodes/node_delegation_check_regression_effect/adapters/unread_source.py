# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check source of a process that has no live one: every check reads unread.

The replay source answers None for a check with no recorded reading and never invents one; this source has no recording at
all, so it answers None for every check. The run then records each selected check as unread and raises no alarm.
"""

from __future__ import annotations

from datetime import datetime

from omnimarket.nodes.node_delegation_check_regression_effect.models.model_check_regression import (
    ModelCheckReading,
)


class UnreadCheckSource:
    def previous(self, check_id: str, *, before: datetime) -> ModelCheckReading | None:
        return None

    def run(
        self, check_id: str, *, since: datetime, timeout_seconds: int
    ) -> ModelCheckReading | None:
        return None


__all__ = ["UnreadCheckSource"]
