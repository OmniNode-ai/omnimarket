# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI entry point for node_frozen_repo_change_verdict_compute.

Usage:
    python -m omnimarket.nodes.node_frozen_repo_change_verdict_compute < change.json

Reads one ModelFrozenRepoChangeRequest as JSON on stdin and writes the result as JSON on stdout.
Exit 0 for FINISH, 3 for PORT.
"""

from __future__ import annotations

import sys

from omnimarket.nodes.node_frozen_repo_change_verdict_compute.handlers.handler_frozen_repo_change_verdict import (
    HandlerFrozenRepoChangeVerdict,
)
from omnimarket.nodes.node_frozen_repo_change_verdict_compute.models.model_frozen_repo_change_verdict import (
    EnumChangeVerdict,
    ModelFrozenRepoChangeRequest,
)

_EXIT_PORT = 3


def main() -> int:
    request = ModelFrozenRepoChangeRequest.model_validate_json(sys.stdin.read())
    result = HandlerFrozenRepoChangeVerdict().handle(request)
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return _EXIT_PORT if result.verdict is EnumChangeVerdict.PORT else 0


if __name__ == "__main__":
    raise SystemExit(main())
