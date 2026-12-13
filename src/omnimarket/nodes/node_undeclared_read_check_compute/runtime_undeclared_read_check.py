# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request entry of the undeclared read check: a unified diff on stdin or in a file, the overlay roots by flag.

    python -m omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check --diff-file change.diff --overlays-root <dir>

A read inside a node is also declared by that node's own contract.yaml (name and default), read under --repo-root.

Exit 0: no undeclared read (or the diff adds no read at all). Exit 1: a read no overlay declares is added.
Exit 3: the diff adds a read and the declared_settings register could not be read from the roots, so the
check refuses to answer rather than guess. Exit 2: a usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from omnimarket.handlers.overlay_documents_reader import (
    load_node_contracts,
    load_overlay_documents,
    read_text_file,
)
from omnimarket.nodes.node_undeclared_read_check_compute.handlers import (
    HandlerUndeclaredReadCheck,
)
from omnimarket.nodes.node_undeclared_read_check_compute.handlers.handler_undeclared_read_check import (
    SCOPE_PREFIXES,
    node_directory,
)
from omnimarket.nodes.node_undeclared_read_check_compute.models import (
    ModelUndeclaredReadCheckRequest,
)

EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_UNREAD = 3


def _tree_files(repo_root: str) -> list[str]:
    """Repository-relative paths of every file the check scopes, sorted."""
    root = Path(repo_root)
    found: set[str] = set()
    for top in SCOPE_PREFIXES:
        base = root / top
        if base.is_dir():
            found.update(
                str(p.relative_to(root)) for p in base.rglob("*") if p.is_file()
            )
    found.update(
        str(p.relative_to(root)) for p in root.glob("Dockerfile*") if p.is_file()
    )
    return sorted(found)


def tree_diff(repo_root: str) -> str:
    """One unified diff that adds every line of every scoped file, so the diff check judges the whole tree."""
    parts: list[str] = []
    for path in _tree_files(repo_root):
        try:
            lines = (Path(repo_root) / path).read_text().splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        if not lines:
            continue
        body = "".join(f"+{line}\n" for line in lines)
        parts.append(
            f"diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}"
        )
    return "".join(parts)


def baseline_key(path: str, kind: str, name: str) -> str:
    """A baseline line: the path's short digest, the read kind and the setting name (the digest keeps file names out of the list)."""
    return f"{hashlib.sha256(path.encode()).hexdigest()[:12]} {kind} {name}"


def _baseline_lines(path: str) -> set[str]:
    return {
        line.strip()
        for line in read_text_file(path).splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def tree_main(baseline_path: str, repo_root: str, roots: list[str]) -> int:
    """Judge the whole tree against the shrink-only baseline of reads that are undeclared today."""
    diff_text = tree_diff(repo_root)
    handler = HandlerUndeclaredReadCheck()
    first = handler.handle(
        ModelUndeclaredReadCheckRequest(diff_text=diff_text, overlay_documents={})
    )
    result = handler.handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=diff_text,
            overlay_documents=load_overlay_documents(roots),
            contract_documents=load_node_contracts(
                repo_root,
                {
                    node
                    for read in first.reads
                    if (node := node_directory(read.path)) is not None
                },
            ),
        )
    )
    if not result.register_present and result.undeclared:
        sys.stderr.write(
            "undeclared-read-check: UNREAD, no declared_settings register was found under "
            f"{roots or 'any overlay root (none given)'}\n"
        )
        return EXIT_UNREAD
    shown = {baseline_key(r.path, r.kind.value, r.name): r for r in result.undeclared}
    current = set(shown)
    listed = _baseline_lines(baseline_path)
    for key in sorted(current - listed):
        read = shown[key]
        sys.stderr.write(
            f"undeclared-read-check: REFUSED {read.path}:{read.line} reads {read.kind.value} {read.name} [{key}]: no overlay or own node "
            "contract.yaml declares it and the baseline does not list it; declare it, the baseline never widens\n"
        )
    for key in sorted(listed - current):
        sys.stderr.write(
            f"undeclared-read-check: STALE {key}: now declared or gone, delete this line from the baseline (it only shrinks)\n"
        )
    if current != listed:
        return EXIT_REFUSED
    sys.stdout.write(
        f"undeclared-read-check: tree holds {len(current)} baselined undeclared read(s), none new\n"
    )
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_undeclared_read_check_compute")
    parser.add_argument(
        "--diff-file", default="-", help="unified diff to judge; - reads stdin"
    )
    parser.add_argument(
        "--overlays-root",
        action="append",
        default=[],
        help="an overlays directory (holding <name>/overlay.yaml); a path list with : is split",
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="the repository root holding the nodes whose contract.yaml may declare an env read",
    )
    parser.add_argument(
        "--tree-baseline",
        default="",
        help="judge the whole tree against this shrink-only baseline file instead of a diff",
    )
    args = parser.parse_args(argv)
    roots = [part for value in args.overlays_root for part in value.split(":") if part]
    if args.tree_baseline:
        return tree_main(args.tree_baseline, args.repo_root, roots)
    if args.diff_file == "-":
        diff_text = sys.stdin.read()
    else:
        diff_text = read_text_file(args.diff_file)
    handler = HandlerUndeclaredReadCheck()
    first = handler.handle(
        ModelUndeclaredReadCheckRequest(diff_text=diff_text, overlay_documents={})
    )
    if not first.reads:
        sys.stdout.write("undeclared-read-check: the diff adds no read of a setting\n")
        return EXIT_OK
    result = handler.handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=diff_text,
            overlay_documents=load_overlay_documents(roots),
            contract_documents=load_node_contracts(
                args.repo_root,
                {
                    node
                    for read in first.reads
                    if (node := node_directory(read.path)) is not None
                },
            ),
        )
    )
    if not result.register_present and result.undeclared:
        sys.stderr.write(
            f"undeclared-read-check: UNREAD, the diff adds {len(result.reads)} read(s) and no declared_settings "
            f"register was found under {roots or 'any overlays root (none given)'}\n"
        )
        return EXIT_UNREAD
    for read in result.undeclared:
        sys.stderr.write(
            f"undeclared-read-check: REFUSED {read.path}:{read.line} reads {read.kind.value} {read.name}, "
            "which no overlay and no contract.yaml of its own node declares; declare it with its default in the node contract.yaml\n"
        )
    if result.refused:
        return EXIT_REFUSED
    sys.stdout.write(
        f"undeclared-read-check: {len(result.reads)} added read(s), all declared\n"
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
