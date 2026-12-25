# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lab_proof_record_compute`` (OMN-19998).

``write --lane L --ticket OMN-n --head SHA --host H --command C --observed O --known-good G --known-bad B``
prints the record, to be posted as the PR's Lab comment with ``onex scm pr-comment <owner/repo#n> --body-file``.
``check --head SHA`` reads a PR body or comment on standard input and exits 0 when a record names the head.
Exit 64 usage (a missing field), 65 refused.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from .handlers.handler_lab_proof_record import HandlerLabProofRecord
from .models.model_lab_proof_request import ModelLabProofRequest


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="node_lab_proof_record_compute")
    sub = p.add_subparsers(dest="op", required=True)
    for name in ("write",):
        s = sub.add_parser(name)
        s.add_argument("--lane", required=True)
        s.add_argument("--ticket", required=True)
        for flag in ("host", "head", "command", "observed", "known-good", "known-bad"):
            s.add_argument(f"--{flag}", required=True)
        s.add_argument("--read-at", default="")
    c = sub.add_parser("check")
    c.add_argument("--head", required=True)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return 64 if exc.code else 0
    handler = HandlerLabProofRecord()
    if args.op == "check":
        res = handler.handle(
            ModelLabProofRequest(
                operation="check", text=sys.stdin.read(), head=args.head
            )
        )
    else:
        fields = {
            "ticket_id": args.ticket,
            "host": args.host,
            "runner": args.lane,
            "commit_sha": args.head,
            "probe_command": args.command,
            "probe_stdout": args.observed,
            "known_good": args.known_good,
            "known_bad": args.known_bad,
            "run_timestamp": args.read_at
            or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        res = handler.handle(ModelLabProofRequest(operation="write", fields=fields))
    sys.stdout.write(res.stdout)
    sys.stderr.write(res.stderr)
    return res.code
