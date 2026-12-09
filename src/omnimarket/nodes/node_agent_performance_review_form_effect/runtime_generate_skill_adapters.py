# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line entry that generates multi-host adapter files for orchestrator nodes."""

import argparse
import sys
from pathlib import Path

from omnimarket.handlers import skill_adapter_generator as generator
from omnimarket.nodes.node_agent_performance_review_form_effect import skill_generation

NODES_DIR = generator.NODES_DIR


def main(argv: list[str] | None = None, *, nodes_dir: Path = NODES_DIR) -> int:
    parser = argparse.ArgumentParser(
        description="Generate multi-host adapter files for orchestrator nodes."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Log actions without writing files",
    )
    parser.add_argument(
        "--node",
        metavar="NODE_NAME",
        default=None,
        help="Generate adapters for a single named node only (e.g. node_ticket_pipeline)",
    )
    parser.add_argument(
        "--output-dir",
        metavar="DIR",
        default=str(generator.ADAPTERS_DIR),
        help=f"Output directory for generated adapters (default: {generator.ADAPTERS_DIR})",
    )
    parser.add_argument(
        "--canonical-codex-skills",
        action="store_true",
        help="Generate/check the exact manifest-backed Codex skill paths only",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail when canonical Codex skill output would change",
    )
    args = parser.parse_args(argv)

    if args.canonical_codex_skills:
        return skill_generation.run_apr_canonical_cli(
            args,
            adapters_dir=generator.ADAPTERS_DIR,
            nodes_dir=nodes_dir,
            generate=generator.generate_canonical_codex_skills,
            logger_name=__name__,
        )

    output_dir = Path(args.output_dir)
    nodes = generator.discover_orchestrator_nodes(nodes_dir, filter_node=args.node)

    if not nodes:
        sys.stdout.write(
            "No orchestrator nodes found"
            + (f" matching '{args.node}'" if args.node else "")
            + ". Add node_role: orchestrator to a node's metadata.yaml to generate adapters.\n"
        )
        return 0

    prefix = "[DRY RUN] " if args.dry_run else ""
    generated = 0
    for node_dir, metadata, contract in nodes:
        paths = generator.generate_adapters_for_node(
            node_dir=node_dir,
            metadata=metadata,
            contract=contract,
            output_dir=output_dir,
            dry_run=args.dry_run,
        )
        sys.stdout.write(f"{prefix}Generated adapters for {node_dir.name}:\n")
        for kind, path in paths.items():
            sys.stdout.write(f"  {kind}: {path}\n")
        generated += 1

    sys.stdout.write(f"\n{prefix}Total: {generated} node(s) processed.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
