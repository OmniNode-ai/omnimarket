# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``count`` prints this host's transcript counts for one hour; ``compare`` runs the comparison over count files."""

from __future__ import annotations

import argparse
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from omnimarket.nodes.node_capture_arrival_compare_effect.handlers import (
    HandlerCaptureArrivalCompare,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.count_transcript_hour import (
    count_transcript_hour,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.load_settings import (
    window_length,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    ModelCaptureArrivalCompareRequest,
    ModelHostTranscriptCount,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    count = commands.add_parser("count")
    count.add_argument("--root", type=Path, action="append", required=True)
    count.add_argument("--host", default=socket.gethostname())
    compare = commands.add_parser("compare")
    compare.add_argument("--published", type=Path, action="append", default=[])
    for command in (count, compare):
        command.add_argument("--window-end", type=datetime.fromisoformat)
    args = parser.parse_args(argv)
    end = args.window_end or datetime.now(UTC).replace(
        minute=0, second=0, microsecond=0
    )
    if args.command == "count":
        start = end - window_length()
        files = (
            path
            for root in args.root
            for path in sorted(root.rglob("*.jsonl"))
            if path.stat().st_mtime >= start.timestamp()
        )
        published = ModelHostTranscriptCount(
            host=args.host,
            window_start=start,
            window_end=end,
            sources=(
                count_transcript_hour(
                    (p.read_text(errors="replace") for p in files), start, end
                ),
            ),
        )
        sys.stdout.write(published.model_dump_json() + "\n")
        return 0
    handler = HandlerCaptureArrivalCompare()
    result = handler.handle(
        ModelCaptureArrivalCompareRequest(
            correlation_id=uuid4(),
            window_end=end,
            published=tuple(
                ModelHostTranscriptCount.model_validate_json(p.read_text())
                for p in args.published
            ),
        )
    )
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return 1 if result.failures else 0


if __name__ == "__main__":
    sys.exit(main())
