# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``install`` the pinned build, or ``read`` one repository at one commit as JSON."""

from __future__ import annotations

import argparse
import sys
import urllib.request
import uuid
from pathlib import Path

from omnimarket.nodes.node_enola_graph_effect.adapters.enola_process import (
    EnolaRefusedError,
)
from omnimarket.nodes.node_enola_graph_effect.container.container_enola_graph import (
    build_handler,
    read_settings,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.handler_enola_graph import (
    install_pinned,
)
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaGraphRequest,
)


def _fetch(url: str, timeout: int) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as answer:
        return bytes(answer.read())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_enola_graph")
    parser.add_argument("--settings", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser(
        "install", help="install the pinned build and check its digests"
    )
    install.add_argument(
        "--from-file",
        type=Path,
        help="a pinned wheel or binary on this host; nothing is fetched",
    )
    read = commands.add_parser("read", help="typed claims for one commit")
    read.add_argument("--repo", required=True)
    read.add_argument("--ref", default="HEAD", help="a commit or ref of the clone")
    read.add_argument("--base", help="also check callers of signatures changed since")
    read.add_argument(
        "--part-file",
        action="append",
        default=[],
        help="also say where the names this file imports are defined; repeatable",
    )
    args = parser.parse_args(argv)
    settings = read_settings(args.settings)
    if args.command == "install":
        try:
            path = install_pinned(settings, _fetch, args.from_file)
        except EnolaRefusedError as exc:
            sys.stderr.write(f"refused: {exc}\n")
            return 1
        sys.stdout.write(f"{path}\n")
        return 0
    handler = build_handler(settings)
    result = handler.handle(
        ModelEnolaGraphRequest(
            correlation_id=str(uuid.uuid4()),
            repo=args.repo,
            ref=args.ref,
            base=args.base,
            part_files=tuple(args.part_file),
        )
    )
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
