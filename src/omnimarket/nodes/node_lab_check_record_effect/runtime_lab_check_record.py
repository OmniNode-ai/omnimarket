# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lab_check_record_effect.runtime_lab_check_record``: run one lab check, publish it, exit with its code."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.nodes.node_lab_check_record_effect.handlers.handler_lab_check_record import (
    HandlerLabCheckRecord,
)
from omnimarket.nodes.node_lab_check_record_effect.models.model_lab_check_record import (
    ModelLabCheckRecordRequest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_lab_check_record_effect")
    parser.add_argument("--ticket", required=True)
    parser.add_argument("--repo-dir", required=True, type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--evidence-id", default=None)
    parser.add_argument("--bus-lane", default="dev")
    parser.add_argument("--kafka-bootstrap", default=None)
    args = parser.parse_args(argv)
    handler = HandlerLabCheckRecord()
    result = handler.handle(
        ModelLabCheckRecordRequest(
            ticket_id=args.ticket,
            repo_dir=args.repo_dir,
            revision=args.revision,
            evidence_id=args.evidence_id,
            bus_lane=args.bus_lane,
            kafka_bootstrap=args.kafka_bootstrap,
        )
    )
    for run in result.runs:
        sys.stdout.write(run.model_dump_json() + "\n")
    return result.runs[0].exit_code


if __name__ == "__main__":
    raise SystemExit(main())
