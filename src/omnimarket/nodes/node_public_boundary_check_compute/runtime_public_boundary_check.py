# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check's one command (OMN-27154).

``python -m omnimarket.nodes.node_public_boundary_check_compute --base-ref REF [--root DIR]``

Judges what the working tree adds against REF. Exit 0 when the change adds no lab host name
and no lab-only node, 1 otherwise. A checkout where REF does not resolve (a hook in a clone with no base) judges nothing and says so;
CI always holds the pull request base.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_public_boundary_check_compute.adapters.readers import (
    added_lines,
    added_node_names,
    effective_base,
    resolves,
)
from omnimarket.nodes.node_public_boundary_check_compute.handlers.handler_public_boundary_check import (
    HandlerPublicBoundaryCheck,
)
from omnimarket.nodes.node_public_boundary_check_compute.models.model_public_boundary import (
    ModelBoundaryRequest,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--root", default=".")
    args = parser.parse_args(None if argv is None else list(argv))
    root = Path(args.root)
    if not resolves(root, args.base_ref):
        sys.stdout.write(
            f"SKIP: base ref {args.base_ref} does not resolve here; nothing judged.\n"
        )
        return 0
    base = effective_base(root, args.base_ref)
    result = HandlerPublicBoundaryCheck().handle(
        ModelBoundaryRequest(
            added_lines=added_lines(root, base),
            added_node_names=added_node_names(root, base),
        )
    )
    for msg in result.violations:
        sys.stdout.write(f"::error::{msg}\n")
    if result.violations:
        sys.stdout.write(
            f"ERROR: {len(result.violations)} lab boundary violation(s) against {base}.\n"
        )
        return 1
    sys.stdout.write(f"OK: no lab host name or lab-only node added against {base}.\n")
    return 0
