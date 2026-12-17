# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI for node_active_work_binding_compute.

Reads the tracker file and the three input files the caller names, prints one line per
unbound row (row id | next step | missing binding) and exits 1 when any, else 0.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from omnimarket.models.active_work_binding.model_active_work_binding_request import (
    ModelActiveWorkBindingRequest,
)
from omnimarket.nodes.node_active_work_binding_compute.handlers.handler_active_work_binding import (
    HandlerActiveWorkBinding,
    parse_tracker_rows,
)


def _read(path: str) -> str:
    # The CLI boundary reads the files the caller names; the handler gets content only.
    return Path(path).read_text()  # node-purity-ok: CLI boundary


def _lines(path: str) -> frozenset[str]:
    return frozenset(line.strip() for line in _read(path).splitlines() if line.strip())


def main(argv: list[str], handler: HandlerActiveWorkBinding) -> int:
    parser = argparse.ArgumentParser(prog="node_active_work_binding_compute")
    parser.add_argument("--tracker", required=True, help="tracker markdown file")
    parser.add_argument(
        "--claims",
        required=True,
        help="queue line names with an open CLAIM, one per line",
    )
    parser.add_argument(
        "--open-prs",
        required=True,
        help="open pull requests as repo#number, one per line",
    )
    parser.add_argument(
        "--ticket-criteria",
        required=True,
        help="JSON file mapping ticket id to criteria text",
    )
    args = parser.parse_args(argv)
    request = ModelActiveWorkBindingRequest(
        rows=parse_tracker_rows(_read(args.tracker)),
        claim_lines=_lines(args.claims),
        open_prs=_lines(args.open_prs),
        ticket_criteria=json.loads(_read(args.ticket_criteria)),
    )
    result = handler.handle(request)
    for row in result.unbound:
        sys.stdout.write(f"{row.row_id} | {row.next_step} | {row.missing_binding}\n")
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], HandlerActiveWorkBinding()))
