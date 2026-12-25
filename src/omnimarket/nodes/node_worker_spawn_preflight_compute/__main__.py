# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_worker_spawn_preflight_compute``: judge this process's environment; exit 3 and name the variable on a refusal."""

from __future__ import annotations

import os
import sys

from omnimarket.nodes.node_worker_spawn_preflight_compute.handlers.handler_worker_spawn_preflight import (
    HandlerWorkerSpawnPreflight,
)
from omnimarket.nodes.node_worker_spawn_preflight_compute.models.model_worker_spawn_preflight import (
    ModelWorkerSpawnPreflightRequest,
)

EXIT_REFUSED = 3


def main() -> int:
    result = HandlerWorkerSpawnPreflight().handle(
        ModelWorkerSpawnPreflightRequest(environment=dict(os.environ))
    )
    if not result.admitted:
        sys.stderr.write(result.message + "\n")
        return EXIT_REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main())
