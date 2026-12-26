# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One capture pass on this machine.

    python -m omnimarket.nodes.node_jarvis_turn_capture_effect.runtime_jarvis_turn_capture [--database-path P] [--position-path P] [--max-turns N]

Prints the typed result. Exit 0 when the pass finished, 3 otherwise.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.contract_settings import (
    contract_settings,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.handlers.handler_jarvis_turn_capture import (
    HandlerJarvisTurnCapture,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.models import (
    EnumJarvisTurnCaptureStatus,
    ModelJarvisTurnCaptureRequest,
)
from omnimarket.nodes.node_jarvis_turn_capture_effect.protocols import (
    ProtocolAgentTurnPublisher,
)

NODE = "node_jarvis_turn_capture_effect"


def main(
    argv: Sequence[str] | None = None,
    *,
    publisher: ProtocolAgentTurnPublisher | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog=NODE)
    parser.add_argument("--database-path")
    parser.add_argument("--position-path")
    parser.add_argument("--max-turns", type=int)
    args = parser.parse_args(argv)
    handler = HandlerJarvisTurnCapture(
        publisher=publisher or DeclaredBrokerPublisher(NODE),
        settings=contract_settings(),
    )
    result = handler.handle(ModelJarvisTurnCaptureRequest(**vars(args)))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.status is EnumJarvisTurnCaptureStatus.OK else 3


if __name__ == "__main__":
    sys.exit(main())
