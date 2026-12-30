# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A listed folder answers git reads only as its own checkout (OMN-28773).

Git climbs from a folder without its own Git data to the checkout around it and answers with that history, and a
local branch named ``origin/<branch>`` passes for a missing remote branch. Neither is read.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

from omnimarket.models.closeout_scope_overlay import (
    EnumCloneLocation,
    ModelCloseoutScopeOverlay,
    ModelPrRepository,
)
from omnimarket.models.model_own_checkout import (
    ModelOwnCheckoutAnswer,
    ModelOwnCheckoutRequest,
)

# ``git -C <folder> <args>`` in the caller's own environment, failing by its return code.
GitRun = Callable[..., "subprocess.CompletedProcess[str]"]


class HandlerOwnCheckout:
    """Whether a folder is the top of its own work tree, or itself a bare repository."""

    def __init__(self, run: GitRun) -> None:
        self._run = run

    def handle(self, request: ModelOwnCheckoutRequest) -> ModelOwnCheckoutAnswer:
        return ModelOwnCheckoutAnswer(readable=self._read(request))

    def _read(self, request: ModelOwnCheckoutRequest) -> bool:
        clone = request.clone
        done = self._run(
            clone,
            "rev-parse",
            "--is-bare-repository",
            "--is-inside-work-tree",
            "--absolute-git-dir",
            "--show-cdup",
        )
        if done.returncode != 0:
            return False
        bare, inside, git_dir, *up = done.stdout.split("\n")
        if bare == "true":
            own = Path(git_dir).resolve() == clone.resolve()
        else:
            own = inside == "true" and not "".join(up).strip()
        if not own or request.branch is None:
            return own
        ref = remote_ref(request.branch)
        return self._run(clone, "rev-parse", "-q", "--verify", ref).returncode == 0


def remote_ref(branch: str) -> str:
    """The full name of origin's branch: a local branch or a tag cannot answer for it."""
    return f"refs/remotes/origin/{branch}"


def clone_path(home: Path, repository: ModelPrRepository) -> Path:
    if repository.location is EnumCloneLocation.REGISTRY_ROOT:
        return home
    if repository.location is EnumCloneLocation.BESIDE_REGISTRY:
        # ``Path.parent`` is lexical and the shell's ``..`` is physical: a registry root that is a
        # symlink (the lab hosts') has its siblings beside the target, not beside the link.
        return home.resolve().parent / repository.name
    return home / repository.name


def _readable(run: GitRun, clone: Path, branch: str | None = None) -> bool:
    request = ModelOwnCheckoutRequest(clone=clone, branch=branch)
    return HandlerOwnCheckout(run).handle(request).readable


def readable(run: GitRun, clone: Path) -> Path:
    """The folder when it is its own checkout; else a path below it that is no folder, so every read of it fails."""
    return clone if _readable(run, clone) else clone / ".git-not-its-own-checkout"


def unread_clones(
    run: GitRun, closeout: object, overlay: ModelCloseoutScopeOverlay | None
) -> tuple[str, ...]:
    """The listed repositories whose folder or remote branch is not read; none when no registry root is wired."""
    home: Path | None = getattr(closeout, "home_root", None)
    if home is None or overlay is None:
        return ()
    return tuple(
        r.name
        for r in overlay.pr_repositories
        if not _readable(run, clone_path(home, r), r.default_branch)
    )


def named_unread(names: tuple[str, ...]) -> str:
    return f" (not read: {', '.join(names)})" if names else ""


__all__ = [
    "HandlerOwnCheckout",
    "clone_path",
    "named_unread",
    "readable",
    "remote_ref",
    "unread_clones",
]
