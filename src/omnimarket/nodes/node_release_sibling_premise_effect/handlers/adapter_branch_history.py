# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local git branch history of the release sibling-premise read effect."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_dev_merge_redeploy_trigger_effect.handlers.adapter_dev_merge_redeploy_git import (
    expand_clone_dir,
)
from omnimarket.nodes.node_release_sibling_premise_effect.models.model_sibling_premise_read_failed import (
    EnumSiblingPremiseReadFailure,
    SiblingPremiseReadError,
)

_SHA = re.compile(r"^[0-9a-f]{40}$")
Runner = Callable[..., Any]


class GitBranchHistory:
    """First-parent branch history from a local clone (no fetch, no network)."""

    def __init__(self, *, run: Runner = subprocess.run, timeout: float = 30.0) -> None:
        self._run = run
        self._timeout = timeout

    def _git(self, clone_dir: str, *args: str) -> str:
        clone = str(expand_clone_dir(clone_dir))
        try:
            done: subprocess.CompletedProcess[str] = self._run(
                ["git", "-C", clone, *args],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SiblingPremiseReadError(
                EnumSiblingPremiseReadFailure.CLONE_UNREADABLE, str(exc)
            ) from exc
        if done.returncode != 0:
            raise SiblingPremiseReadError(
                EnumSiblingPremiseReadFailure.CLONE_UNREADABLE,
                f"git {' '.join(args)} failed: {done.stderr.strip()[-300:]}",
            )
        return done.stdout.strip()

    def head(self, clone_dir: str, branch: str) -> str:
        sha = self._git(clone_dir, "rev-parse", branch)
        if not _SHA.match(sha):
            raise SiblingPremiseReadError(
                EnumSiblingPremiseReadFailure.CLONE_UNREADABLE, f"bad head {sha!r}"
            )
        return sha

    def first_parent_walk(
        self, clone_dir: str, branch: str, limit: int
    ) -> tuple[str, ...]:
        commits = self._git(
            clone_dir, "rev-list", "--first-parent", "--max-count", str(limit), branch
        )
        return tuple(sha for sha in commits.split() if _SHA.match(sha))

    def commit_time(self, clone_dir: str, sha: str) -> datetime:
        return datetime.fromisoformat(
            self._git(clone_dir, "show", "-s", "--format=%cI", sha)
        )

    def descendants(self, clone_dir: str, branch: str, sha: str) -> tuple[str, ...]:
        # Find descendants through every parent. Restricting this search to
        # first parents would lose commits behind a merged side branch's tip.
        tip = self.head(clone_dir, branch)
        commits = self._git(clone_dir, "rev-list", "--ancestry-path", f"{sha}..{tip}")
        descendants = set(commits.split())
        if not descendants:
            return ()

        # Once a first parent lacks the revision, all its ancestors do too.
        # The number of descendants therefore bounds the prefix we need.
        mainline = self.first_parent_walk(clone_dir, tip, len(descendants))
        return tuple(commit for commit in mainline if commit in descendants)
