# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Injected boundaries: the agent's store, the read position and publication."""

from typing import Protocol

from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_cursor import (
    ModelHermesCursor,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_message import (
    ModelHermesMessage,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_turn_captured import (
    ModelHermesTurnCaptured,
)


class ProtocolHermesStore(Protocol):
    """Read a Hermes session store without writing to it."""

    def changed_sessions(
        self, store_path: str, after_id: int
    ) -> tuple[tuple[str, ...], int]: ...

    def messages(
        self, store_path: str, session_id: str, after_id: int
    ) -> tuple[ModelHermesMessage, ...]: ...

    def model_of(self, store_path: str, session_id: str) -> str: ...


class ProtocolCursorStore(Protocol):
    """Keep the read position across restarts."""

    def load(self, state_path: str) -> ModelHermesCursor: ...

    def save(self, state_path: str, cursor: ModelHermesCursor) -> None: ...


class ProtocolTurnPublisher(Protocol):
    """Publish one turn and return only after the broker acknowledged it."""

    def publish(self, topic: str, key: str, event: ModelHermesTurnCaptured) -> None: ...
