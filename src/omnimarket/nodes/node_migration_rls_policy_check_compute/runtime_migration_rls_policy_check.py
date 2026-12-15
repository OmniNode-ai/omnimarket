# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_migration_rls_policy_check_compute.runtime_migration_rls_policy_check``.

Reads every ``src/omnimarket/nodes/*/migrations/*.sql`` under ``--root`` and hands the bytes to the
node. Exit 0 when clean, 1 when at least one file breaks Rule A.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.handlers.closeout_boundary_reads import read_text_file
from omnimarket.models.migration_rls_policy.model_migration_rls_policy_request import (
    ModelMigrationFile,
    ModelMigrationRlsPolicyRequest,
)
from omnimarket.nodes.node_migration_rls_policy_check_compute.handlers.handler_migration_rls_policy_check import (
    HandlerMigrationRlsPolicyCheck,
)

_NODES_GLOB = "src/omnimarket/nodes/*/migrations/*.sql"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_migration_rls_policy_check_compute")
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="repository root to scan"
    )
    args = parser.parse_args(argv)
    files = tuple(
        ModelMigrationFile(
            path=str(path.relative_to(args.root)), sql=read_text_file(path)
        )
        for path in sorted(args.root.glob(_NODES_GLOB))
    )
    result = HandlerMigrationRlsPolicyCheck().handle(
        ModelMigrationRlsPolicyRequest(files=files)
    )
    for line in result.violations:
        sys.stdout.write(line + "\n")
    return 0 if result.clean else 1


if __name__ == "__main__":
    sys.exit(main())
