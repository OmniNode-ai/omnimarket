# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check's one command (OMN-20032).

``python -m omnimarket.nodes.node_dod_evidence_binds_check_compute --base-ref REF [--root DIR] [contracts/OMN-n.yaml ...]``

``--judge`` instead reads one request as JSON on standard input and writes the result, the
judged entries and their answers included, as JSON; it reads no file (OMN-28620).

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


def _judge(text: str, handler: HandlerDodEvidenceBindsCheck) -> int:
    """``--judge``: one request as JSON on standard input, the typed result as JSON out."""
    result = handler.handle(ModelBindsCheckRequest.model_validate_json(text))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    given = list(sys.argv[1:] if argv is None else argv)
    handler = HandlerDodEvidenceBindsCheck()
    if given == ["--judge"]:
        return _judge(sys.stdin.read(), handler)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--root", default=".")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(given)
    root = Path(args.root)
    rels = args.paths
    base_ref = effective_base(root, args.base_ref)
    if not rels:
        rels = changed_contracts(root, base_ref)
    failed = 0
    for rel in rels:
        path = root / rel
        if not path.is_file():
            continue
        result = handler.handle(
            ModelBindsCheckRequest(
                head_text=read_file(path),
                base_text=git_show(root, base_ref, rel),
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
