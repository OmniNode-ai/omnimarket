# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the host's registry root to the handler and print what it found.

``check``                    one line per stale code copy and ownerless ref lock (the hourly unit).
``guard-unpack DEST``        exit 0 when tar or unzip may write into DEST, 1 when refused.
``schedule``                 install | uninstall | status | run-now the hourly timer on this host.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_stale_code_copy_effect.handlers.handler_stale_code_copy import (
    HandlerStaleCodeCopy,
)
from omnimarket.nodes.node_stale_code_copy_effect.handlers.schedule import (
    ModelStaleCopySchedule,
    StaleCopyScheduler,
)
from omnimarket.nodes.node_stale_code_copy_effect.models.model_stale_code_copy import (
    ModelStaleCodeCopyRequest,
)


def _contract_block(name: str) -> dict[str, object]:
    contract = resources.files("omnimarket.nodes.node_stale_code_copy_effect").joinpath(
        "contract.yaml"
    )
    block: dict[str, object] = yaml.safe_load(contract.read_text(encoding="utf-8"))[
        name
    ]
    return block


def load_schedule() -> ModelStaleCopySchedule:
    return ModelStaleCopySchedule.model_validate(_contract_block("schedule"))


def build_container() -> ModelONEXContainer:
    container = ModelONEXContainer()

    async def register() -> None:
        await container.service_registry.register_instance(
            interface=HandlerStaleCodeCopy, instance=HandlerStaleCodeCopy()
        )

    asyncio.run(register())
    return container


def _schedule(args: argparse.Namespace) -> int:
    scheduler = StaleCopyScheduler(schedule=load_schedule())
    if args.verb == "install":
        if not args.registry_root:
            sys.stderr.write("REFUSED stale-code-copy: pass --registry-root\n")
            return 2
        root = Path(args.registry_root)
        code, text = scheduler.install(
            registry_root=root,
            python=root / args.venv / "bin" / "python",
            extra_roots=[Path(p) for p in args.extra_root],
        )
    else:
        actions = {
            "uninstall": scheduler.uninstall,
            "status": scheduler.status,
            "run-now": scheduler.run_now,
        }
        code, text = actions[args.verb]()
    sys.stdout.write(text)
    return code


def _parser() -> argparse.ArgumentParser:
    roots = argparse.ArgumentParser(add_help=False)
    roots.add_argument(
        "--registry-root", default="", help="the directory holding the canonical clones"
    )
    roots.add_argument(
        "--extra-root",
        action="append",
        default=[],
        help="a further clone whose nested clones are code copies too (repeatable)",
    )
    parser = argparse.ArgumentParser(prog="stale_code_copy")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", parents=[roots])
    commands.add_parser("guard-unpack", parents=[roots]).add_argument("destination")
    schedule = commands.add_parser("schedule", parents=[roots])
    schedule.add_argument("verb", choices=("install", "uninstall", "status", "run-now"))
    schedule.add_argument(
        "--venv",
        default="omnimarket/.venv",
        help="the venv the unit runs, under the registry root; never a worktree's",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "schedule":
        return _schedule(args)
    if not args.registry_root:
        sys.stderr.write("REFUSED stale-code-copy: pass --registry-root\n")
        return 2
    missing = [p for p in args.extra_root if not Path(p).is_dir()]
    if missing:
        # A named clone that is not there is an error, not an empty reading.
        sys.stderr.write(f"REFUSED stale-code-copy: not a directory: {missing[0]}\n")
        return 2
    handler = build_container().get_service(HandlerStaleCodeCopy)
    result = handler.handle(
        ModelStaleCodeCopyRequest.model_validate(
            {
                "operation": "check" if args.command == "check" else "guard_unpack",
                "registry_root": args.registry_root,
                "extra_roots": tuple(args.extra_root),
                "destination": getattr(args, "destination", ""),
                "limits": _contract_block("runtime"),
            }
        )
    )
    if args.command == "check":
        sys.stdout.write("".join(f"{line}\n" for line in result.lines))
        sys.stderr.write(f"stale-code-copy: read {len(result.copies)} copies\n")
        return 0
    if result.refused:
        sys.stderr.write(f"REFUSED unpack: {result.reason}\n")
        return 1
    return 0
