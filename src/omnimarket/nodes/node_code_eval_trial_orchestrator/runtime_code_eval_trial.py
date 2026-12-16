# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run a single, versioned code-eval exercise or rebuild its private evidence."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial import run
from omnimarket.nodes.node_code_eval_trial_orchestrator.orchestration.trial_report import (
    replay,
    verify_offline,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("offline", "verify", "live", "report"))
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--ticket", default="OMN-22703")
    parser.add_argument("--gate", type=Path)
    parser.add_argument("--endpoint-sha256")
    args = parser.parse_args()
    path = args.evidence.resolve()
    if args.command in ("report", "verify"):
        result = verify_offline(path) if args.command == "verify" else replay(path)
        sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
        return
    if args.command == "live" and (not args.gate or not args.endpoint_sha256):
        parser.error("live requires --gate and --endpoint-sha256")
    if args.command == "offline" and (args.gate or args.endpoint_sha256):
        parser.error("offline never takes a live endpoint or gate")
    run(
        args.repo.resolve(),
        args.ticket,
        path,
        gate=args.gate,
        endpoint_sha256=args.endpoint_sha256,
    )


if __name__ == "__main__":
    main()
