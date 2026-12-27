# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the judge touch reads and writes: the worker's own diff and the work ledger."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_pr_landing_judge_touch_effect.models.model_judge_touch import (
    ModelJudgeTouchObservation,
)


class ProtocolJudgeTouchPort(Protocol):
    def read_judge_touch(
        self, repo: str, dispatch_head: str, head: str, base: str, number: str
    ) -> ModelJudgeTouchObservation: ...

    def ledger_append(self, row: str) -> tuple[bool, str]: ...
