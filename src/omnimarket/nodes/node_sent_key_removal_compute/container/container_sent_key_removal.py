# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolSentKeyRemoval`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_sent_key_removal import HandlerSentKeyRemoval
from omnimarket.nodes.node_sent_key_removal_compute.protocols.protocol_sent_key_removal import (
    ProtocolSentKeyRemoval,
)

SENT_KEY_REMOVAL: Final[ProtocolSentKeyRemoval] = HandlerSentKeyRemoval()
