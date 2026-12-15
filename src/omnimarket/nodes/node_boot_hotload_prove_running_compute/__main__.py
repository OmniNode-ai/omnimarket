# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a runtime's /ready body on stdin and print one prove-running reading per item as JSON.

``curl -s <runtime>/ready | python -m omnimarket.nodes.node_boot_hotload_prove_running_compute --target dev``. The
parse counts are read from ``--parse-counts <file>`` (a ModelParseCounts JSON) when the runtime serves them.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.boot_hotload.model_boot_hotload import (
    ModelBootHotloadRequest,
    ModelParseCounts,
)
from omnimarket.nodes.node_boot_hotload_prove_running_compute.handlers.handler_boot_hotload_prove_running import (
    HandlerBootHotloadProveRunning,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--parse-counts", type=Path, default=None)
    args = parser.parse_args(argv)
    counts = (
        ModelParseCounts.model_validate_json(args.parse_counts.read_text())
        if args.parse_counts
        else None
    )
    request = ModelBootHotloadRequest(
        target=args.target,
        read_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        ready=json.load(sys.stdin),
        parse_counts=counts,
    )
    result = HandlerBootHotloadProveRunning().handle(request)
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
