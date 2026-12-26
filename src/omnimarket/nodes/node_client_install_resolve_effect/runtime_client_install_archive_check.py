# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_client_install_resolve_effect.runtime_client_install_archive_check`` (OMN-27909).

Runs the archive check over retrieved receipts directories. Exit 0 when the
evidence holds, 1 with one reason per line when it does not. The permitted
command lines are read from the file the caller names.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_client_install_resolve_effect.container.container_client_install import (
    load_install_check_config,
)
from omnimarket.nodes.node_client_install_resolve_effect.install_archive_check import (
    check_pull_request_archive,
    check_replay_archive,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="client-install-archive-check")
    parser.add_argument("--mode", required=True, choices=["replay", "pull_request"])
    parser.add_argument("--permitted", required=True, type=Path)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--pull-request", type=int)
    parser.add_argument("--public-version", default="")
    parser.add_argument("directories", nargs="+", type=Path)
    args = parser.parse_args(argv)
    config = load_install_check_config()
    permitted = json.loads(args.permitted.read_text("utf-8"))
    if args.mode == "replay":
        errors = check_replay_archive(
            args.directories,
            head_sha=args.head_sha,
            permitted=permitted["replay"],
            config=config,
        )
    else:
        if args.pull_request is None or not args.public_version:
            parser.error("pull_request needs --pull-request and --public-version")
        if len(args.directories) != 1:
            parser.error("pull_request checks one directory")
        errors = check_pull_request_archive(
            args.directories[0],
            head_sha=args.head_sha,
            pull_request_number=args.pull_request,
            public_version=args.public_version,
            permitted=permitted["pull_request"],
            config=config,
        )
    for error in errors:
        sys.stderr.write(f"{error}\n")
    sys.stdout.write(f"archive-check: {'FAIL' if errors else 'PASS'}\n")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
