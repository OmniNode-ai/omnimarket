# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse a new migration that replaces a view a number at or above its own already replaced.

A node's migrations apply in filename order, but a database that already holds the higher
number applies a newly added lower one afterwards, and the older view text then stands with no
error. A new file is one the checkout holds that neither the base ref nor the merge base holds.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.nodes.node_migration_view_order_check_effect.models.model_migration_view_order import (
    ModelMigrationViewOrderRequest,
    ModelMigrationViewOrderResult,
)

NODE_NAME = "node_migration_view_order_check_effect"
CONTRACT = resources.files(f"omnimarket.nodes.{NODE_NAME}") / "contract.yaml"
_NODES = "src/omnimarket/nodes"
_MIGRATION_RE = re.compile(rf"^{_NODES}/[^/]+/migrations/(\d+)[^/]*\.sql$")
_VIEW_RE = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:MATERIALIZED\s+)?VIEW\s+"
    r'(?:IF\s+NOT\s+EXISTS\s+)?(?:"?\w+"?\.)?"?(\w+)',
    re.IGNORECASE,
)
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def replaced_views(sql: str) -> set[str]:
    """Return the names of the views this SQL creates or replaces."""
    return {name.lower() for name in _VIEW_RE.findall(_COMMENT_RE.sub(" ", sql))}


def run_text(command: Sequence[str], root: str, timeout: float) -> str:
    """Run a command in root and return its standard output, or raise with its error."""
    try:
        result = subprocess.run(
            list(command),
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(str(exc)) from exc
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines() or [f"exit {result.returncode}"]
        raise RuntimeError(f"{' '.join(command[:2])}: {lines[0]}")
    return result.stdout


class HandlerMigrationViewOrderCheck:
    """Judge the new view replacements of one checkout against the base ref."""

    def handle(
        self, request: ModelMigrationViewOrderRequest
    ) -> ModelMigrationViewOrderResult:
        root = request.repo_root
        if not (Path(root) / ".git").exists():
            return ModelMigrationViewOrderResult(
                notices=(f"view order not judged: {root} is not a git checkout",)
            )
        contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
        settings = contract["config"]["migration_view_order"]
        base = str(settings["base_ref"])
        git_timeout = float(settings["git_timeout_seconds"])

        def git(*args: str) -> str:
            return run_text(["git", *args], root, git_timeout)

        def names(*args: str) -> set[str]:
            return {
                path for path in git(*args).splitlines() if _MIGRATION_RE.match(path)
            }

        merge_base = git("merge-base", base, "HEAD").strip()
        on_base = names("ls-tree", "-r", "--name-only", base, "--", _NODES)
        known = on_base | names(
            "ls-tree", "-r", "--name-only", merge_base, "--", _NODES
        )
        new: dict[str, set[str]] = {}
        for file in sorted(Path(root).glob(f"{_NODES}/*/migrations/*.sql")):
            path = file.relative_to(root).as_posix()
            if path in known or not _MIGRATION_RE.match(path):
                continue
            views = replaced_views(file.read_text(encoding="utf-8"))
            if views:
                new[path] = views
        if not new:
            return ModelMigrationViewOrderResult()

        violations: list[str] = []
        base_views: dict[str, set[str]] = {}
        for path, views in new.items():
            number = int(Path(path).name.split("_", 1)[0].removesuffix(".sql"))
            folder = path.rsplit("/", 1)[0]
            for other in sorted(on_base):
                match = _MIGRATION_RE.match(other)
                if other.rsplit("/", 1)[0] != folder or match is None:
                    continue
                if int(match.group(1)) < number:
                    continue
                if other not in base_views:
                    base_views[other] = replaced_views(git("show", f"{base}:{other}"))
                for view in sorted(views & base_views[other]):
                    violations.append(
                        f"{path}: replaces view '{view}', which {other} on {base} "
                        f"already replaced with a number at or above {number}; the older "
                        "text would win where the other is applied. Take a higher number "
                        f"and start from the view text on {base}."
                    )

        notices = self._open_changes(root, base, new, settings, git)
        return ModelMigrationViewOrderResult(
            violations=tuple(violations), notices=tuple(notices)
        )

    def _open_changes(
        self,
        root: str,
        base: str,
        new: Mapping[str, set[str]],
        settings: Mapping[str, object],
        git: Callable[..., str],
    ) -> list[str]:
        """Name the open changes whose own migrations replace one of the same views."""
        wanted = set().union(*new.values())
        try:
            listing = json.loads(
                run_text(
                    [
                        "gh",
                        "pr",
                        "list",
                        "--state",
                        "open",
                        "--limit",
                        str(settings["open_change_limit"]),
                        "--json",
                        "number,headRefName",
                    ],
                    root,
                    float(str(settings["gh_timeout_seconds"])),
                )
            )
        except (RuntimeError, ValueError) as exc:
            return [f"open changes not read: {exc}"]
        notices: list[str] = []
        unreadable = 0
        for change in sorted(listing, key=lambda item: item["number"]):
            head = f"refs/remotes/origin/{change['headRefName']}"
            try:
                changed = git(
                    "diff",
                    "--name-only",
                    "--diff-filter=AMR",
                    f"{base}...{head}",
                    "--",
                    _NODES,
                ).splitlines()
                for path in changed:
                    if not _MIGRATION_RE.match(path):
                        continue
                    sql = git("show", f"{head}:{path}")
                    local = Path(root) / path
                    # The change under judgement is itself open; it is not named.
                    if path in new and local.read_text(encoding="utf-8") == sql:
                        continue
                    for view in sorted(wanted & replaced_views(sql)):
                        notices.append(
                            f"open change #{change['number']} also replaces view "
                            f"'{view}' in {path}"
                        )
            except RuntimeError:
                unreadable += 1
        if unreadable:
            notices.append(
                f"{unreadable} open change(s) not readable from this checkout"
            )
        return notices
