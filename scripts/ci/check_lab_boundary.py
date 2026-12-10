#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CI gate: this public repository holds no new lab machinery (OMN-27154).

The lab's own tooling belongs in the private operator tooling repository. Two
rules keep it from growing here while it is moved out:

1. A tracked file may not name a lab host. A file that already does is pinned in
   ``lab_boundary_baseline.json`` with its count of mentions; a new file, or a
   larger count in a pinned file, is refused.
2. A node package whose name falls under ``LAB_ONLY_NODE_PATTERNS`` may not be
   added. The nodes that already exist are pinned in the same baseline.

The baseline only shrinks: ``--write-baseline`` rewrites it from the current
tree and refuses any entry the existing baseline does not already hold. A
pinned entry that has gone from the tree is a stale pin and is refused too, so
the move out of this repository is what shrinks the file.

Host names are built by join so this script does not name them itself.

Exit codes: 0 = clean; 1 = violations found; 2 = invocation error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

LAB_HOSTS = tuple("h" + digits for digits in ("051", "053", "201", "202", "101", "105"))
HOST_REGEX = r"\b(" + "|".join(LAB_HOSTS) + r")\b"

LAB_ONLY_NODE_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"node_lab_.*",
        r"node_host_(?!introspection_announce_effect$).*",
        r"node_host_introspection_announce_effect",
        r"node_landing_.*",
        r"node_pr_landing_.*",
        r"node_remote_lane_.*",
        r"node_floor_fill_.*",
        r"node_lane_host_.*",
        r"node_lane_placement_.*",
        r"node_claude_pool_.*",
        r"node_claude_token_pool_effect",
        r"node_pool_.*",
        r"node_runner_pool_.*",
        r"node_overlay_drift.*",
        r"node_projection_lab_.*",
        r"node_projection_host_disk",
        r"node_projection_pr_landing",
        r"node_work_ledger_host_mirror_effect",
        r"node_work_ledger_landing_mirror",
        r"node_volume_config_drift_sweep",
        r"node_tart_host_admission_compute",
        r"node_idle_slot_fill_effect",
        r"node_job_log_filler_effect",
        r"node_pipeline_fill",
        r"node_rsd_fill_compute",
        r"node_refill_sprint_orchestrator",
        r"node_codex_landing_compute",
        r"node_pytest_full_suite_host_guard",
        r"node_private_hosted_minutes_watch_effect",
        r"node_omnidash_host_effect",
        r"node_operator_.*",
        r"node_cloud_session_placement_effect",
    )
)

NODES_DIR = "src/omnimarket/nodes"
BASELINE_PATH = Path(__file__).with_name("lab_boundary_baseline.json")
_GIT_LOCATION_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
_SELF = {
    "scripts/ci/check_lab_boundary.py",
    "scripts/ci/lab_boundary_baseline.json",
}


def path_key(path: str) -> str:
    """Pin a path by digest, so the baseline itself names no private path."""
    return hashlib.sha256(path.encode()).hexdigest()[:16]


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        env={k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV},
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def host_file_counts(root: Path) -> dict[str, int]:
    """Count lab host mentions per tracked text file."""
    out = _git(root, "grep", "-I", "-c", "-E", HOST_REGEX, "--", ".")
    counts: dict[str, int] = {}
    for line in out.splitlines():
        path, _, count = line.rpartition(":")
        if path and path not in _SELF:
            counts[path] = int(count)
    return dict(sorted(counts.items()))


def lab_only_nodes(root: Path) -> list[str]:
    """Node package names under the lab-only patterns, from tracked files."""
    names: set[str] = set()
    prefix = NODES_DIR + "/"
    for path in _git(root, "ls-files", "--", NODES_DIR).splitlines():
        parts = path[len(prefix) :].split("/")
        if len(parts) > 1 and any(
            p.fullmatch(parts[0]) for p in LAB_ONLY_NODE_PATTERNS
        ):
            names.add(parts[0])
    return sorted(names)


def load_baseline() -> dict[str, object]:
    if not BASELINE_PATH.exists():
        return {"host_files": {}, "lab_only_nodes": []}
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


def find_violations(
    host_files: dict[str, int],
    nodes: list[str],
    baseline: dict[str, object],
) -> list[str]:
    pinned_files: dict[str, int] = dict(baseline["host_files"])  # type: ignore[arg-type]
    pinned_nodes = set(baseline["lab_only_nodes"])  # type: ignore[call-overload]
    problems: list[str] = []
    for path, count in host_files.items():
        key = path_key(path)
        if key not in pinned_files:
            problems.append(
                f"{path}: names a lab host ({count}x); lab host names stay out of this public repository"
            )
        elif count > pinned_files[key]:
            problems.append(
                f"{path}: names a lab host {count}x, pinned at {pinned_files[key]}"
            )
    for name in nodes:
        if name not in pinned_nodes:
            problems.append(
                f"{NODES_DIR}/{name}: new lab-only node; it belongs in the private operator tooling repository"
            )
    current = {path_key(p) for p in host_files}
    for path in sorted(set(pinned_files) - current):
        problems.append(
            f"{path}: stale pin (no lab host named any more); drop it with --write-baseline"
        )
    for name in sorted(pinned_nodes - set(nodes)):
        problems.append(
            f"{NODES_DIR}/{name}: stale pin (node gone); drop it with --write-baseline"
        )
    return problems


def write_baseline(host_files: dict[str, int], nodes: list[str]) -> list[str]:
    """Write the baseline; refuse to grow an existing one."""
    if BASELINE_PATH.exists():
        old = load_baseline()
        grown = [
            p
            for p, c in host_files.items()
            if c > dict(old["host_files"]).get(path_key(p), 0)  # type: ignore[call-overload]
        ] + [n for n in nodes if n not in set(old["lab_only_nodes"])]  # type: ignore[call-overload]
        if grown:
            return [f"baseline would grow: {g}" for g in grown]
    BASELINE_PATH.write_text(
        json.dumps(
            {
                "host_files": {path_key(p): c for p, c in host_files.items()},
                "lab_only_nodes": nodes,
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args(argv)
    if not (args.root / NODES_DIR).is_dir():
        print(
            f"ERROR: run from the repository root ({NODES_DIR} not found)",
            file=sys.stderr,
        )
        return 2
    host_files = host_file_counts(args.root)
    nodes = lab_only_nodes(args.root)
    if args.write_baseline:
        problems = write_baseline(host_files, nodes)
    else:
        problems = find_violations(host_files, nodes, load_baseline())
    for problem in problems:
        print(f"lab-boundary: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(
        f"lab-boundary: OK ({len(host_files)} pinned host files, {len(nodes)} pinned lab-only nodes)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
