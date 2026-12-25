# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stable checkout of a pushed branch that a unit is installed from (OMN-22171).

A lane checks out only under ``omni_worktrees`` or in a linked worktree, and a unit never runs from either (both are
removed when the lane ends, OMN-26549). This makes a standalone clone of the unit's registry project under
``<registry_root>/.onex_state/branch-installs/<unit>/<revision>/<project>`` at the commit of the pushed branch. The
branch is read from the canonical clone's ``refs/remotes/origin/<branch>``, which a ``git push`` from any worktree of
that clone updates, so nothing is fetched over the network. One directory per revision: a reinstall never rewrites a
tree a running tick imports from, and a rollback still finds the tree the previous unit names.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]

# How long a branch install is protected from the host reconcile's re-render onto the canonical clone, when the
# request names no expiry of its own.
BRANCH_INSTALL_TTL = timedelta(hours=72)


def default_expiry() -> str:
    return (datetime.now(UTC) + BRANCH_INSTALL_TTL).strftime("%Y-%m-%dT%H:%M:%SZ")


def pushed_revision(run: Runner, canonical: Path, branch: str, expected: str) -> str:
    """The commit of the pushed ``branch`` as the canonical clone holds it, checked against ``expected``."""
    found = run(
        [
            "git",
            "-C",
            str(canonical),
            "rev-parse",
            "--verify",
            "--quiet",
            f"refs/remotes/origin/{branch}^{{commit}}",
        ]
    )
    revision = found.stdout.strip()
    if found.returncode or not revision:
        raise ValueError(
            f"{canonical} has no pushed branch origin/{branch}: push it, or refresh the clone's ref with "
            "the canonical clone sync (refresh --branch), then install again"
        )
    if expected and not revision.startswith(expected):
        raise ValueError(
            f"origin/{branch} is at {revision}, not the expected revision {expected}"
        )
    return revision


def require_entry_file(
    run: Runner, canonical: Path, revision: str, entry_file: str
) -> None:
    if run(
        ["git", "-C", str(canonical), "cat-file", "-e", f"{revision}:{entry_file}"]
    ).returncode:
        raise ValueError(f"{entry_file} is absent at {revision}")


def checkout_path(registry_root: Path, unit: str, project: str, revision: str) -> Path:
    return (
        registry_root / ".onex_state/branch-installs" / unit / revision[:12] / project
    )


def make_checkout(run: Runner, canonical: Path, target: Path, revision: str) -> None:
    """A standalone clone of ``canonical`` at ``revision``, built aside and renamed into place.

    A directory already at ``target`` is kept as it is; the installer's checkout check then refuses one that is
    dirty or at another commit. A local clone hard-links the object store, so a commit pushed from a worktree is
    present without a fetch.
    """
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        for argv in (
            ["git", "clone", "--quiet", "--no-checkout", str(canonical), str(staging)],
            ["git", "-C", str(staging), "checkout", "--quiet", "--detach", revision],
        ):
            done = run(argv)
            if done.returncode:
                raise ValueError(
                    f"cannot check out {revision} into {target}: {done.stderr.strip()}"
                )
        staging.rename(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
