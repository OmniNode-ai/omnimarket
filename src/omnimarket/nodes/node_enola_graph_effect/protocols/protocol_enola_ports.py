# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a reading takes from outside: its settings and the process that runs the tool."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaSettings,
)


class ProtocolEnolaPorts(Protocol):
    def settings(self) -> ModelEnolaSettings: ...

    def run(self, argv: Sequence[str], timeout: int) -> tuple[int, str]:
        """Exit code and the last output."""
        ...
