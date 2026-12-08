# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse a new or changed dod_evidence item that binds no criterion the contract lists (OMN-20032).

repo-evidence dod-verify refuses such an item only once the pull request is open. This check
runs the same refusal at authoring time. An item is judged when it is absent from the base
version of its contract or differs from the base item with the same id. It is refused when
``binds_ac`` is empty or missing, or names a label no ``requirements[].acceptance[].id`` lists.
An item scoped ``local_done_gate`` is unbound by design and is not judged.

Usage: python -m omnimarket.handlers.dod_evidence_binds_check --base-ref REF [--root DIR] contracts/OMN-n.yaml ...
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

_UNBOUND_SCOPE = "local_done_gate"
_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


def _git_env() -> dict[str, str]:
    """Environment without the git location variables a hook exports, so ``-C`` is honoured."""
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}


def _load(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    doc = yaml.safe_load(text)
    return doc if isinstance(doc, dict) else {}


def _labels(doc: dict[str, Any]) -> set[str]:
    return {
        str(a.get("id"))
        for r in doc.get("requirements") or []
        for a in (r.get("acceptance") or [])
        if isinstance(a, dict)
    }


def find_violations(head_text: str, base_text: str | None) -> list[str]:
    head = _load(head_text)
    base_items = {
        i.get("id"): i
        for i in _load(base_text).get("dod_evidence") or []
        if isinstance(i, dict)
    }
    labels = _labels(head)
    found: list[str] = []
    for item in head.get("dod_evidence") or []:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if base_items.get(item_id) == item:
            continue  # carried unchanged
        if item.get("execution_scope") == _UNBOUND_SCOPE:
            continue
        binds = item.get("binds_ac")
        if isinstance(binds, str):
            binds = [binds]
        if not binds:
            found.append(
                f"{item_id}: empty binds_ac (bind a criterion label the contract lists)"
            )
            continue
        missing = sorted(str(b) for b in binds if str(b) not in labels)
        if missing:
            found.append(
                f"{item_id}: binds_ac names {', '.join(missing)}, which the contract "
                f"requirements do not list (listed: {', '.join(sorted(labels)) or 'none'})"
            )
    return found


def _git_show(root: Path, ref: str, rel: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(root), "show", f"{ref}:{rel}"],
        capture_output=True,
        text=True,
        check=False,
        env=_git_env(),
    )
    return proc.stdout if proc.returncode == 0 else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--root", default=".")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    root = Path(args.root)
    rels = args.paths
    if not rels:
        diff = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "diff",
                "--name-only",
                "--diff-filter=AM",
                args.base_ref,
                "--",
                "contracts",
            ],
            capture_output=True,
            text=True,
            check=True,
            env=_git_env(),
        )
        rels = [
            p
            for p in diff.stdout.split()
            if Path(p).name.startswith("OMN-") and p.endswith(".yaml")
        ]
    failed = 0
    for rel in rels:
        path = root / rel
        if not path.is_file():
            continue
        for msg in find_violations(
            path.read_text("utf-8"), _git_show(root, args.base_ref, rel)
        ):
            sys.stdout.write(f"::error file={rel}::{rel}: {msg}\n")
            failed += 1
    if failed:
        sys.stdout.write(
            f"ERROR: {failed} new or changed dod_evidence item(s) bind no listed criterion.\n"
        )
        return 1
    sys.stdout.write(
        f"OK: {len(rels)} contract(s) checked; no new or changed dod_evidence item binds nothing.\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
