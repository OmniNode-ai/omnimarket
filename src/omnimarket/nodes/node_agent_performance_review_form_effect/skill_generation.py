# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Generate the native APR skill from its declared MCP contracts."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open() as stream:
        return yaml.safe_load(stream) or {}


RUNTIME_TRUTH_BEGIN = "<!-- BEGIN GENERATED CODEX RUNTIME TRUTH: do not edit -->"
RUNTIME_TRUTH_END = "<!-- END GENERATED CODEX RUNTIME TRUTH -->"


def upsert_runtime_truth_block(content: str, block: str) -> str:
    """Replace only generator-owned truth, preserving hand-authored skill prose."""
    if RUNTIME_TRUTH_BEGIN in content or RUNTIME_TRUTH_END in content:
        if (
            content.count(RUNTIME_TRUTH_BEGIN) != 1
            or content.count(RUNTIME_TRUTH_END) != 1
        ):
            raise ValueError(
                "skill has malformed generator-owned runtime-truth markers"
            )
        start = content.index(RUNTIME_TRUTH_BEGIN)
        end = content.index(RUNTIME_TRUTH_END, start) + len(RUNTIME_TRUTH_END)
        # Keep the existing separator after the end marker.  Adding a new
        # newline here would make every idempotent run grow the file by one
        # blank line, especially for complete files rendered by this module.
        return content[:start] + block.rstrip("\n") + content[end:]
    insertion = content.find("## Arguments")
    if insertion < 0:
        raise ValueError("skill has no ## Arguments insertion point")
    return content[:insertion] + block + "\n" + content[insertion:]


APR_SKILL = "agent-performance-review"
APR_NODES = (
    "node_agent_performance_review_start_orchestrator",
    "node_agent_performance_review_finish_orchestrator",
)


def render_shared_mcp_skill(contracts_root: Path, source: Path) -> str:
    """Resolve both tool routes against the installed contracts before rendering."""
    rows: list[str] = []
    names: set[str] = set()
    for node in APR_NODES:
        contract = _load_yaml(contracts_root / node / "contract.yaml")
        try:
            tools = contract["mcp"]["tools"]
            dispatch = contract["runtime_dispatch"]
            expected = (
                dispatch["command_topic"],
                dispatch["terminal_events"]["success"],
                dispatch["terminal_events"]["failure"],
            )
            if not isinstance(tools, list) or len(tools) != 1:
                raise ValueError(f"Expected one declared MCP tool in {node}")
            tool = tools[0]
            declared = (
                tool["command_topic"],
                tool["completed_topic"],
                tool["failed_topic"],
            )
            name, description = tool["tool_name"], tool["description"]
            if not all(
                isinstance(item, str) and item.strip()
                for item in (*declared, name, description)
            ):
                raise ValueError(f"Empty MCP tool declaration in {node}")
            if declared != expected:
                raise ValueError(f"Inconsistent MCP topics for {node}/{name}")
            rows.append(
                f"- `{name}` — {description.strip()} Command `{declared[0]}`, completion `{declared[1]}`, failure `{declared[2]}`."
            )
            names.add(name)
        except (KeyError, TypeError) as exc:
            raise ValueError(f"Incomplete MCP tool declaration in {node}") from exc
    if names != {"start_task", "finish_task"} or len(rows) != 2:
        raise ValueError(
            "APR requires exactly the start_task and finish_task MCP tools"
        )
    block = "\n".join(
        (
            RUNTIME_TRUTH_BEGIN,
            "## OmniNode connection",
            "",
            "Use the configured OmniNode MCP server. Each tool publishes a command and waits for its completion or failure event.",
            "",
            *rows,
            RUNTIME_TRUTH_END,
        )
    )
    return upsert_runtime_truth_block(source.read_text(encoding="utf-8"), block)


def shared_skill_outputs(
    output_dir: Path, skills: dict[str, str] | None
) -> dict[Path, str]:
    """Map shared MCP skill names to their canonical output files."""
    return {
        output_dir / slug / "SKILL.md": content
        for slug, content in (skills or {}).items()
    }


def reconcile_shared_skills(
    shared_outputs: dict[Path, str], *, dry_run: bool, check: bool
) -> list[Path]:
    """Write or report drift for the explicitly supplied shared MCP skills."""
    drift: list[Path] = []
    for path, desired in shared_outputs.items():
        if not path.is_file() or path.read_text(encoding="utf-8") != desired:
            drift.append(path)
            if not dry_run and not check:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(desired, encoding="utf-8")
    return drift


def generate_apr_canonical_skills(
    *,
    output_dir: Path,
    adapters_dir: Path,
    nodes_dir: Path,
    canonical_output: bool,
    dry_run: bool,
    check: bool,
    generate: Callable[..., tuple[Path, ...]],
) -> tuple[Path, ...]:
    """Combine the native APR skill with the canonical adapter inventory."""
    source = adapters_dir / "codex" / "skills" / APR_SKILL / "SKILL.md"
    authored = output_dir / APR_SKILL / "SKILL.md"
    content = render_shared_mcp_skill(
        nodes_dir, authored if authored.is_file() else source
    )
    paths = generate(
        output_dir,
        shared_mcp_skills={APR_SKILL: content},
        dry_run=dry_run,
        check=check,
    )
    if canonical_output:
        other_hosts = (
            adapters_dir / "claude_code" / f"{APR_SKILL}_SKILL.md",
            adapters_dir.parents[2]
            / "plugins"
            / "onex"
            / "skills"
            / APR_SKILL
            / "SKILL.md",
        )
        for destination in other_hosts:
            if (
                destination.exists()
                and destination.read_text(encoding="utf-8") == content
            ):
                continue
            if check:
                raise RuntimeError(f"Regenerate {destination}")
            if not dry_run:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content, encoding="utf-8")
    return paths


def run_apr_canonical_cli(
    args: argparse.Namespace,
    *,
    adapters_dir: Path,
    nodes_dir: Path,
    generate: Callable[..., tuple[Path, ...]],
    logger_name: str,
) -> int:
    """Run the canonical adapter command, including APR's shared-host outputs."""
    canonical_output = Path(args.output_dir).resolve() == adapters_dir.resolve()
    output_dir = (
        Path(args.output_dir) / "codex" / "skills"
        if canonical_output
        else Path(args.output_dir)
    )
    try:
        paths = generate_apr_canonical_skills(
            output_dir=output_dir,
            adapters_dir=adapters_dir,
            nodes_dir=nodes_dir,
            canonical_output=canonical_output,
            dry_run=args.dry_run,
            check=args.check,
            generate=generate,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        logging.getLogger(logger_name).error(
            "Canonical Codex skill generation failed: %s", exc
        )
        return 1
    prefix = "[DRY RUN] " if args.dry_run else ""
    action = "Checked" if args.check else "Generated"
    sys.stdout.write(
        f"{prefix}{action} {len(paths)} canonical Codex skill paths in {output_dir}\n"
    )
    return 0
