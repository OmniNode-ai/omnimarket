# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The card, the clock and the trainer process behind one port; bound in contract.yaml."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_ci_red_decision_train_effect.models.model_ci_red_decision_train_request import (
    ModelTrainerJob,
    ModelTrainerReport,
)


class TrainerFailedError(RuntimeError):
    """The trainer process did not finish with a readable report."""


@runtime_checkable
class ProtocolDecisionTrainerBackend(Protocol):
    def monotonic(self) -> float: ...

    def free_memory_mib(self, gpu_index: int, timeout_s: int) -> int | None: ...

    def run(self, job: ModelTrainerJob) -> ModelTrainerReport: ...
