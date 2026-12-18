# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runner port of the Mac-step run pass: the only place a command is executed (OMN-27861)."""

from __future__ import annotations

from typing import Protocol

from ..models.model_mac_step_run import ModelMacStepRunOutcome


class ProtocolMacStepRunner(Protocol):
    """Runs one argv and reports the host's load per core."""

    def run(
        self, argv: tuple[str, ...], *, timeout_s: float
    ) -> ModelMacStepRunOutcome: ...

    def load_per_core(self) -> float: ...
