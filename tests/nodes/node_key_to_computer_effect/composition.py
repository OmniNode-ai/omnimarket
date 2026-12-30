# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The container as onex-api fills it: what the API hands in, then the handlers (OMN-28737)."""

from __future__ import annotations

from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_lock import (
    HandlerKeyLock,
)
from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_to_computer import (
    HandlerKeyToComputerAnswer,
    HandlerKeyToComputerCollect,
    HandlerKeyToComputerShow,
    HandlerKeyToComputerStart,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    ModelKeyToComputerLimits,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_handlers import (
    ANSWER_REQUEST,
    COLLECT_KEY,
    HOST,
    KEY_LOCK,
    SHOW_REQUEST,
    START_REQUEST,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_host import (
    ProtocolKeyToComputerHost,
)


def build_container(
    host: ProtocolKeyToComputerHost, limits: ModelKeyToComputerLimits
) -> ModelONEXContainer:
    container = ModelONEXContainer()

    def hold(interface: type[Any], instance: object) -> None:
        run_coro_sync(
            container.service_registry.register_instance(
                interface=interface, instance=instance
            )
        )

    hold(HOST, host)
    hold(ModelKeyToComputerLimits, limits)
    hold(KEY_LOCK, HandlerKeyLock())
    hold(START_REQUEST, HandlerKeyToComputerStart(container))
    hold(ANSWER_REQUEST, HandlerKeyToComputerAnswer(container))
    hold(COLLECT_KEY, HandlerKeyToComputerCollect(container))
    hold(SHOW_REQUEST, HandlerKeyToComputerShow(container))
    return container
