# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Everything a round takes from outside: settings, a model, commands, the bus, the clock."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Protocol

from omnimarket.nodes.node_code_finding_round_effect.models.model_code_finding_round import (
    ModelFindingAnswer,
    ModelFindingModel,
    ModelRoundSettings,
)


class ProtocolCodeFindingRoundPorts(Protocol):
    def settings(self) -> ModelRoundSettings: ...

    def topics(self) -> Mapping[str, str]:
        """The publish topics by short event name, as the contract names them."""
        ...

    def now(self) -> datetime: ...

    def run(
        self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: int
    ) -> tuple[int, str, str]:
        """Exit code, stdout, stderr."""
        ...

    async def ask(
        self, model: ModelFindingModel, system: str, prompt: str
    ) -> ModelFindingAnswer:
        """Text in, text out. A model that does not answer is an error, not a raise."""
        ...

    async def publish(
        self, events: Sequence[tuple[str, dict[str, object]]], lane: str
    ) -> None: ...
