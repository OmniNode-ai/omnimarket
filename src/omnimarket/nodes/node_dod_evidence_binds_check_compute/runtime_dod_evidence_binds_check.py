# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check's one command (OMN-20032).

``python -m omnimarket.nodes.node_dod_evidence_binds_check_compute --base-ref REF [--root DIR] [contracts/OMN-n.yaml ...]``

With no path, every added or modified ``contracts/OMN-*.yaml`` against REF is read. Exit 0 when
no new or changed dod_evidence item is unbound, 1 otherwise.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_dod_evidence_binds_check_compute.adapters.readers import (
    changed_contracts,
    effective_base,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--root", default=".")
    parser.add_argument("--ticket-bus-lane")
    parser.add_argument("--ticket-read-timeout-s", type=float)
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(None if argv is None else list(argv))
    root = Path(args.root)
    rels = args.paths
    base_ref = effective_base(root, args.base_ref)
    if not rels:
        rels = changed_contracts(root, base_ref)
    read = (args.ticket_bus_lane, args.ticket_read_timeout_s)
    handler = HandlerDodEvidenceBindsCheck()
    failed = 0
    for rel in rels:
        for msg in handler.check_contract(args.root, base_ref, rel, read):
            sys.stdout.write(f"::error file={rel}::{rel}: {msg}\n")
            failed += 1
    if failed:
        sys.stdout.write(
            f"ERROR: {failed} new or changed dod_evidence item(s) bind no listed criterion.\n"
        )
        return 1
    sys.stdout.write(
        f"OK: {len(rels)} contract(s) checked; no new or changed dod_evidence item binds nothing.\n"
    )
    return 0
