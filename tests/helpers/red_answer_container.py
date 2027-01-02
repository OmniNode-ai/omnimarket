# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The container the two repair-line readers are built from in a test (OMN-28851)."""

from __future__ import annotations

from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.node_red_answer_compute import NodeRedAnswerCompute
from omnimarket.protocols.protocol_red_answer import RED_ANSWER


def build_container() -> ModelONEXContainer:
    container = ModelONEXContainer()
    run_coro_sync(
        container.service_registry.register_instance(
            interface=RED_ANSWER, instance=NodeRedAnswerCompute()
        )
    )
    return container
