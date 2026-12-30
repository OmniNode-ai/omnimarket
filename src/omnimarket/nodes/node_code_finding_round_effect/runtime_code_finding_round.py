# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``run``, ``resume`` a halted agent, ``page``, ``admit`` or ``refute`` entries, ``install``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import uuid
from importlib import resources
from pathlib import Path

from omnimarket.nodes.node_code_finding_round_effect.container.container_code_finding_round import (
    build_handler,
    read_settings,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.handler_code_finding_round import (
    load_state,
    save_state,
)
from omnimarket.nodes.node_code_finding_round_effect.handlers.list_page import (
    render_page,
)
from omnimarket.nodes.node_code_finding_round_effect.models.model_code_finding_round import (
    ModelCodeFindingRoundRequested,
    ModelRoundState,
)


def render_units(settings_path: Path) -> dict[str, str]:
    """The service and timer of this interpreter. The node, not the timer, holds the limits."""
    templates = resources.files("omnimarket.nodes.node_code_finding_round_effect")
    return {
        name: templates.joinpath("templates", f"{name}.tmpl")
        .read_text("utf-8")
        .format(python=sys.executable, settings=settings_path)
        for name in ("onex-code-findings.service", "onex-code-findings.timer")
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_code_finding_round")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="one round within the declared limits")
    run.add_argument("--settings", required=True, type=Path)
    run.add_argument("--repo")
    run.add_argument("--ignore-quiet-hours", action="store_true")
    resume = commands.add_parser("resume", help="clear the halt after failures")
    resume.add_argument("--settings", required=True, type=Path)
    page = commands.add_parser("page", help="one page from several state.json files")
    page.add_argument("states", nargs="+", type=Path)
    refute = commands.add_parser("refute", help="drop entries a hand check disproved")
    refute.add_argument("state", type=Path, help="the agent's state.json")
    refute.add_argument("keys", nargs="+")
    admit = commands.add_parser("admit", help="list claims a hand check proved")
    admit.add_argument("--settings", required=True, type=Path)
    admit.add_argument("--repo", required=True)
    admit.add_argument("--sweep", required=True, help="id of the sweep raising them")
    admit.add_argument("symbols", nargs="+")
    install = commands.add_parser("install", help="write this user's systemd timer")
    install.add_argument("--settings", required=True, type=Path)
    install.add_argument("--unit-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)

    if args.command == "install":
        for name, text in render_units(args.settings).items():
            args.unit_dir.mkdir(parents=True, exist_ok=True)
            (args.unit_dir / name).write_text(text, encoding="utf-8")
            sys.stdout.write(f"{args.unit_dir / name}\n")
        return 0
    if args.command == "page":
        states = [
            ModelRoundState.model_validate_json(p.read_text(encoding="utf-8"))
            for p in args.states
        ]
        sys.stdout.write(render_page(states))
        return 0
    if args.command == "refute":
        state = load_state(args.state.parent)
        for key in args.keys:
            state.findings[key] = state.findings[key].model_copy(
                update={"status": "refuted"}
            )
            state.refused_total += 1
        save_state(args.state.parent, state)
        return 0
    if args.command == "resume":
        state_dir = Path(read_settings(args.settings).state_dir)
        state = load_state(state_dir)
        state.halted, state.consecutive_failures = False, 0
        save_state(state_dir, state)
        return 0
    handler = build_handler(args.settings)
    if args.command == "admit":
        added = asyncio.run(handler.admit(args.repo, args.sweep, args.symbols))
        for finding in added:
            sys.stdout.write(f"{finding.path}:{finding.line} {finding.symbol}\n")
        return 0
    result = asyncio.run(
        handler.handle(
            ModelCodeFindingRoundRequested(
                correlation_id=str(uuid.uuid4()),
                ignore_quiet_hours=args.ignore_quiet_hours,
                repo=args.repo,
            )
        )
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    return 1 if result.status in {"failed", "halted", "refused"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
