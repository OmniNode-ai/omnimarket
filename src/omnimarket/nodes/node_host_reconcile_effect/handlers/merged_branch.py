# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Has the branch a pinned unit tree runs merged into the landing branch?

A squash merge leaves the branch head outside the landing history, and later commits may change
the same lines, so neither ancestry nor a tip-to-tip diff answers. The squash commit does:
merging the branch head into it changes nothing.
"""

import subprocess
from collections.abc import Callable
from pathlib import Path

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def merged_commit(run: Run, clone: Path, revision: str, branch: str) -> str:
    """The commit of ``origin/<branch>`` that holds the changes of ``revision``, else ''.

    '' also when ``clone`` cannot answer (it lacks the revision) and when ``revision`` has no
    commit of its own: a pin at an older landing commit is not a merged branch.
    """

    def git(*args: str) -> "subprocess.CompletedProcess[str]":
        return run(["git", "-C", str(clone), *args])

    target = f"origin/{branch}"
    base = git("merge-base", target, revision)
    fork = base.stdout.strip()
    if base.returncode or not fork or fork == revision:
        return ""
    changed = git("diff", "--name-only", "--no-renames", fork, revision)
    paths = changed.stdout.splitlines()
    if changed.returncode or not paths:
        return ""
    landed = git("rev-list", "--reverse", f"{fork}..{target}", "--", *paths)
    for commit in landed.stdout.split():
        merged = git("merge-tree", "--write-tree", commit, revision)
        tree = git("rev-parse", f"{commit}^{{tree}}")
        if not merged.returncode and merged.stdout.split()[:1] == tree.stdout.split():
            return commit
    return ""
