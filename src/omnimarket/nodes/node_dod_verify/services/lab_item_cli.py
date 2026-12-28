# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``lab-item``: the job a lab host runs to read one evidence item (OMN-28460).

Run at the root of a checkout of the contract's revision, which may be detached:
that revision is what the checkout is compared against. It executes the one
named item as a hosted verification does, sends nothing further, prints the
reading as its last line and exits 0 only when the item read VERIFIED.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.nodes.node_dod_verify.models.model_dod_lab_item import (
    ModelLabItemReading,
)
from omnimarket.nodes.node_dod_verify.services.contract_subject import (
    resolve_contract_subject,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

__all__ = ["lab_item_main"]


def lab_item_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="node_dod_verify lab-item")
    for name in ("--ticket-id", "--item-id", "--contract-path", "--contract-sha"):
        parser.add_argument(name, required=True)
    args = parser.parse_args(argv)

    if resolve_contract_subject(Path(args.contract_path)).commit_sha != (
        args.contract_sha
    ):
        sys.stdout.write("this checkout does not hold the asked contract revision\n")
        return 2
    collector = EvidenceCollector()
    collector.only_item = args.item_id
    collector.pin_checkout(Path.cwd(), args.contract_sha)
    try:
        results = collector.collect(args.ticket_id, args.contract_path)
    finally:
        collector.close()
    found = [r for r in results if r.evidence_id == args.item_id]
    if len(found) != 1:
        sys.stdout.write(f"no single result for item {args.item_id}\n")
        return 2
    reading = ModelLabItemReading.model_validate(
        {
            "ticket_id": args.ticket_id,
            "item_id": args.item_id,
            "contract_sha": args.contract_sha,
            "verdict": found[0].status.name,
        }
    )
    sys.stdout.write(reading.model_dump_json() + "\n")
    return 0 if reading.verdict == "VERIFIED" else 1
