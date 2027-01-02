# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's typed local call for a program that can not import it.

``python -m omnimarket.nodes.node_docker_engine_effect inspect-container <id>``
"""

import sys

from omnimarket.nodes.node_docker_engine_effect.handlers.handler_docker_engine import (
    HandlerDockerEngine,
)

if __name__ == "__main__":
    raise SystemExit(HandlerDockerEngine.command_line(sys.argv[1:]))
