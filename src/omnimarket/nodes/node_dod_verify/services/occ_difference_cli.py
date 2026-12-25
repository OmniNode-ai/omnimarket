"""The ``occ-difference`` CLI of node_dod_verify (OMN-20072, OMN-20917)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from omnimarket.nodes.node_dod_verify.models.model_occ_replay import (
    DEFAULT_OCC_CONTEXT,
    ModelOccReplayRecord,
    ModelOccReplayRequest,
)
from omnimarket.nodes.node_dod_verify.services.occ_replay import (
    render_replay_table,
    replay_exit_code,
    replay_records,
)
from omnimarket.nodes.node_dod_verify.services.occ_verdict_difference import (
    classify,
    load_new_verdict,
    load_occ_verdict,
)


def _occ_replay_main(argv: list[str]) -> None:
    """Replay a repository's last merged PRs through both paths (OMN-20917)."""
    parser = argparse.ArgumentParser(
        prog=f"{sys.argv[0]} occ-difference replay",
        description="Classify OCC versus new-path verdicts over merged PRs.",
    )
    parser.add_argument("--repository", required=True)
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--rows-file", type=Path, default=None)
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--occ-context", default=DEFAULT_OCC_CONTEXT)
    parser.add_argument("--max-examined", type=int, default=200)
    parser.add_argument("--record-to", type=Path, default=None)
    parser.add_argument("--table-to", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.rows_file is not None:
        raw = json.loads(args.rows_file.read_text(encoding="utf-8"))
        records = [ModelOccReplayRecord.model_validate(item) for item in raw]
    else:
        if args.work_dir is None:
            parser.error("--work-dir is required without --rows-file")
        # Imported here: the live path's git and verifier I/O is never loaded
        # for a recorded replay.
        from omnimarket.nodes.node_dod_verify.handlers.handler_occ_replay import (
            HandlerOccReplay,
        )

        records = HandlerOccReplay().gather(
            ModelOccReplayRequest(
                repository=args.repository,
                count=args.count,
                occ_context=args.occ_context,
                max_examined=args.max_examined,
                work_dir=args.work_dir,
                verifier_python=Path(sys.executable),
            )
        )
    if args.record_to is not None:
        args.record_to.write_text(
            json.dumps([record.model_dump(mode="json") for record in records], indent=2)
            + "\n",
            encoding="utf-8",
        )
    report = replay_records(records, repository=args.repository, count=args.count)
    if args.rows_file is not None:
        for row in report.rows:
            sys.stderr.write(
                f"replay {args.repository}#{row.pr} head={row.head_sha} "
                f"occ={row.occ_conclusion} new={row.new_admitted} outcome={row.outcome} "
                f"new_reason={row.new_reason} note={row.note}\n"
            )
    if args.table_to is not None:
        args.table_to.write_text(render_replay_table(report), encoding="utf-8")
    sys.stdout.write(report.model_dump_json() + "\n")
    code = replay_exit_code(report)
    if code:
        summary = report.summary
        sys.stderr.write(
            f"::error::replay of {summary.repository}: compared={summary.compared} "
            f"of {summary.target}, unclassified={summary.unclassified}, "
            f"forbidden={summary.forbidden}, unknown={summary.unknown}\n"
        )
    sys.exit(code)


def occ_difference_main() -> None:
    """Compare caller-supplied same-head verdict files (OMN-20072)."""
    if len(sys.argv) > 2 and sys.argv[2] == "replay":
        _occ_replay_main(sys.argv[3:])
        return
    parser = argparse.ArgumentParser(
        prog=f"{sys.argv[0]} occ-difference",
        description="Classify receipt-gate versus OCC verdict differences.",
    )
    parser.add_argument("--dod-dir", type=Path, required=True)
    parser.add_argument("--tickets-file", type=Path, required=True)
    parser.add_argument("--occ-check-run", type=Path, required=True)
    parser.add_argument("--negative-control", action="store_true")
    args = parser.parse_args(sys.argv[2:])
    tickets = [
        line.strip()
        for line in args.tickets_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    result = classify(
        load_occ_verdict(args.occ_check_run),
        load_new_verdict(args.dod_dir, tickets),
        negative_control=args.negative_control,
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    if not result.passed:
        sys.stderr.write(f"::error::{result.message}\n")
    sys.exit(0 if result.passed else 1)
