# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the handlers of this node use of each other, and the keys the container holds them under.

The API that serves the node registers what it hands in, then each handler, in
the order of the keys below.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from omnimarket.nodes.node_key_to_computer_effect.enums.enum_key_send_refusal import (
    EnumKeySendRefusal,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_lock import (
    ModelKeyToLock,
    ModelLockedKey,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    ModelAnswerCall,
    ModelCollectCall,
    ModelKeyToComputerAnswered,
    ModelKeyToComputerCollected,
    ModelKeyToComputerShown,
    ModelKeyToComputerStarted,
    ModelShowCall,
    ModelStartCall,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_host import (
    ProtocolKeyToComputerHost,
)


@dataclass(eq=False)
class KeySendRefusedError(Exception):
    """The request ends here. The HTTP handler has the sentence for each code."""

    code: EnumKeySendRefusal
    retry_after_s: int | None = None


class ProtocolKeyLock(Protocol):
    def handle(self, request: ModelKeyToLock) -> ModelLockedKey: ...

    def from_text(self, text: str) -> bytes: ...

    def code_for(self, request_id: str, public_key: bytes) -> str: ...

    def usable(self, public_key: bytes) -> bool: ...

    def prove(self) -> None: ...


class ProtocolStartRequest(Protocol):
    def handle(self, request: ModelStartCall) -> ModelKeyToComputerStarted: ...

    def remove_old_rows(self) -> None: ...


class ProtocolAnswerRequest(Protocol):
    def handle(self, request: ModelAnswerCall) -> ModelKeyToComputerAnswered: ...

    def person_of(self, claims: Mapping[str, Any]) -> str | None: ...


class ProtocolCollectKey(Protocol):
    async def handle(
        self, request: ModelCollectCall
    ) -> ModelKeyToComputerCollected: ...


class ProtocolShowRequest(Protocol):
    def handle(self, request: ModelShowCall) -> ModelKeyToComputerShown: ...


HOST: type[Any] = ProtocolKeyToComputerHost
KEY_LOCK: type[Any] = ProtocolKeyLock
START_REQUEST: type[Any] = ProtocolStartRequest
ANSWER_REQUEST: type[Any] = ProtocolAnswerRequest
COLLECT_KEY: type[Any] = ProtocolCollectKey
SHOW_REQUEST: type[Any] = ProtocolShowRequest
