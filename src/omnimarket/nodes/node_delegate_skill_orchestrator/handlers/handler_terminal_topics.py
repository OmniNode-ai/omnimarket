# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The terminal topics this node's own contract declares (OMN-20154, OMN-28794).

It moved here from ``port_local_delegation_dispatch``: that module no longer
locates its own ``contract.yaml`` from ``__file__`` (the handler-di-gate
self-load rule). The shared ``contract_section`` reader does the reading, and the
in-process dispatch port asks the singleton ``container_terminal_topics`` holds, so the
declaration still reaches the port through the container.
"""

from __future__ import annotations

import logging
from importlib import resources
from pathlib import Path

from omnimarket.nodes.contract_topics import contract_section

logger = logging.getLogger(__name__)

_NODE_PACKAGE = "omnimarket.nodes.node_delegate_skill_orchestrator"


class HandlerTerminalTopics:
    """The declared terminal topic for one outcome, or ``None`` when unreadable."""

    def handle(self, *, success: bool) -> str | None:
        """Answer from ``runtime_dispatch.terminal_events``.

        An unreadable or incomplete declaration logs a warning and returns
        ``None``, which the port reads as "publish nothing" -- the behaviour
        the in-port reader already had.
        """
        try:
            contract = Path(str(resources.files(_NODE_PACKAGE))) / "contract.yaml"
            topic = contract_section(
                contract,
                "runtime_dispatch",
                "terminal_events",
                "success" if success else "failure",
            )
        except Exception:
            logger.warning(
                "delegate-skill terminal topic unresolved from the packaged contract"
            )
            return None
        return str(topic)
