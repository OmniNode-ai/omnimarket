# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam a delegation readiness scenario runs the onex command line through."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from omnimarket.models.model_scenario_command_outcome import ModelCommandOutcome


class ProtocolScenarioCommandRunner(Protocol):
    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: str | None,
        home: Path,
        timeout_seconds: int,
    ) -> ModelCommandOutcome: ...
