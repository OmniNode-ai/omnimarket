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
    git_show,
    read_file,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
)
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    live_ticket_text,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--root", default=".")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    root = Path(args.root)
    base_ref = effective_base(root, args.base_ref)
    rels = args.paths or changed_contracts(root, base_ref)
    handler = HandlerDodEvidenceBindsCheck()
    failed = 0
    for rel in rels:
        path = root / rel
        if not path.is_file():
            continue
        head = read_file(path)
        result = handler.handle(
            ModelBindsCheckRequest(
                head_text=head,
                base_text=git_show(root, base_ref, rel),
                ticket_text=live_ticket_text(path.stem, head),
            )
        )
        for msg in result.violations:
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
