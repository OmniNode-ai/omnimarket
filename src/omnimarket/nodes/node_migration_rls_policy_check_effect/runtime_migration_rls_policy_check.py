# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_migration_rls_policy_check_effect.runtime_migration_rls_policy_check``.

Reads every ``src/omnimarket/nodes/*/migrations/*.sql`` under ``--root``, hands the text
to the handler and exits 1 when any file turns row level security on for a relation
without creating a policy on it in the same file (OMN-24286).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.nodes.node_migration_rls_policy_check_effect.handlers import (
    HandlerMigrationRlsPolicyCheck,
)
from omnimarket.nodes.node_migration_rls_policy_check_effect.models import (
    ModelMigrationRlsPolicyCheckRequest,
)


def check(root: Path) -> list[str]:
    """Violations across every node migration under ``root``."""
    result = HandlerMigrationRlsPolicyCheck().handle(
        ModelMigrationRlsPolicyCheckRequest(root=root)
    )
    return list(result.violations)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path.cwd(), help="repository root to scan"
    )
    args = parser.parse_args(argv)
    found = check(args.root)
    for line in found:
        sys.stdout.write(line + "\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
