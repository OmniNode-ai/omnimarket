# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCheckTree: the tree one dod_verify command check runs in (OMN-25856).

A deployed verifier mounts its product trees read-only. A command check over such
a tree runs in a writable throwaway clone of it at its HEAD, so a check that
writes into its repository is judged on the product. Such a tree is refused by
name when its HEAD is not on the repository's default branch: freshness compares
HEAD with the tree's own upstream or pin, so it cannot see that.

A tree on a writable mount is run in as it stands: a pull request head in a hosted
run and a lane's worktree are what those runs are asked to judge.

Git runs through the runner the caller passes, under the caller's time bound.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_dod_verify.models.model_check_tree import (
    ModelCheckTree,
    ModelCheckTreeRequest,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumProductCloneFreshness,
    ModelProductCloneResolution,
)

logger = logging.getLogger(__name__)

CHECK_TREE_OFF_DEFAULT_MARKER = "PRODUCT_CLONE_OFF_DEFAULT_BRANCH:"
_SIBLING_REFERENCE = re.compile(r"\.\./([A-Za-z0-9_][\w.-]*)")
CHECK_TREE_COPY_FAILED_MARKER = "CHECK_TREE_COPY_FAILED:"

#: ``run(repo_dir, *git_args)``; item 0 of the answer is the exit code, item 1 stdout.
GitRunner = Callable[..., tuple[Any, ...]]


class HandlerCheckTree:
    """Choose, copy and refresh the tree a command check runs in."""

    def handle(
        self,
        request: ModelCheckTreeRequest,
        run_git: GitRunner,
        materialise: Callable[..., bool],
    ) -> ModelCheckTree:
        as_it_stands = ModelCheckTree(run_cwd=request.run_cwd)
        # Read the mount first: on a writable one no git command is run at all.
        if request.run_cwd is None or not self._mounted_read_only(request.run_cwd):
            return as_it_stands
        cwd = Path(request.run_cwd)
        root = self._read(run_git, cwd, "rev-parse", "--show-toplevel")
        if not root:
            return as_it_stands

        source = Path(root)
        holder = Path(request.scratch_root) / f"dod-verify-tree-{request.run_token}"
        # The same path for every check of one tree in one run, so a locked
        # environment built for it is built once.
        copy = holder / hashlib.sha256(root.encode()).hexdigest()[:12] / source.name
        refusal = self._copy(run_git, materialise, source, copy)
        # A sibling the command reaches by a relative path is copied beside it.
        named = set(_SIBLING_REFERENCE.findall(request.command)) - {source.name}
        for sibling in (source.parent / name for name in sorted(named)):
            if refusal is None and str(sibling) == self._read(
                run_git, sibling, "rev-parse", "--show-toplevel"
            ):
                refusal = self._copy(
                    run_git, materialise, sibling, copy.parent / sibling.name
                )
        if refusal is not None:
            return ModelCheckTree(
                run_cwd=request.run_cwd,
                source_root=root,
                remove_dir=str(holder),
                refusal=refusal,
            )
        return ModelCheckTree(
            run_cwd=str(copy / cwd.resolve().relative_to(source.resolve())),
            source_root=root,
            copy_root=str(copy),
            remove_dir=str(holder),
        )

    def _copy(
        self,
        run_git: GitRunner,
        materialise: Callable[..., bool],
        source: Path,
        copy: Path,
    ) -> str | None:
        """Clone ``source`` at its HEAD into ``copy``; a refusal when it may not."""
        head = self._read(run_git, source, "rev-parse", "HEAD")
        default = self._read(
            run_git,
            source,
            "symbolic-ref",
            "--quiet",
            "--short",
            "refs/remotes/origin/HEAD",
        ).removeprefix("origin/")
        branch = self._read(
            run_git, source, "symbolic-ref", "--quiet", "--short", "HEAD"
        )
        # An unreadable HEAD or default branch fails the ancestor read too.
        on_default = (
            branch in ("", default)
            and run_git(
                source,
                "merge-base",
                "--is-ancestor",
                head,
                f"refs/remotes/origin/{default}",
            )[0]
            == 0
        )
        if not on_default:
            return (
                f"{CHECK_TREE_OFF_DEFAULT_MARKER} {source} has HEAD "
                f"{head or '<unresolved>'} on {branch or 'no branch'}, which is "
                f"not on its default branch {default or '<unreadable>'}. The "
                "command was NOT executed. Put that tree on its default branch."
            )

        url = self._read(run_git, source, "config", "--get", "remote.origin.url")
        checkout = ("--force", "-B", branch, head) if branch else ("--detach", head)
        # The clone's own origin refs are the source's local branches; the
        # fetch from the source replaces them with the source's origin refs.
        refresh: list[tuple[str, ...]] = [
            (
                "fetch",
                "--quiet",
                "--prune",
                "--no-tags",
                str(source),
                "+refs/remotes/origin/*:refs/remotes/origin/*",
            ),
            (
                "symbolic-ref",
                "refs/remotes/origin/HEAD",
                f"refs/remotes/origin/{default}",
            ),
        ]
        if url:
            refresh.append(("remote", "set-url", "origin", url))
        if not (
            materialise(run_git, source, copy, *checkout)
            and all(run_git(copy, *args)[0] == 0 for args in refresh)
        ):
            return (
                f"{CHECK_TREE_COPY_FAILED_MARKER} no writable copy of {source} at "
                f"{head} could be made. The command was NOT executed."
            )
        logger.info("check tree: %s copied from %s at %s", copy, source, head)
        return None

    @staticmethod
    def _mounted_read_only(path: str) -> bool:
        """True when ``path`` is on a read-only mount, as the verifier's trees are."""
        try:
            return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
        except OSError:
            return False

    @staticmethod
    def relocate(tree: ModelCheckTree, path: str) -> str:
        """``path`` inside the copy when it lies inside the copied tree."""
        if tree.copy_root is None or tree.source_root is None:
            return path
        resolved = Path(path).resolve()
        source = Path(tree.source_root).resolve()
        if not resolved.is_relative_to(source):
            return path
        return str(Path(tree.copy_root) / resolved.relative_to(source))

    @staticmethod
    def judge_clone(
        run_git: GitRunner,
        cwd_path: Path,
        *,
        repo_root: str,
        head_sha: str,
        upstream_ref: str | None,
        comparison_sha: str | None,
        comparison_pinned: bool,
        behind: int,
    ) -> ModelProductCloneResolution:
        """Turn a behind-count into a verdict, then apply the dirt check.

        Shared by the live and pinned paths (OMN-18117) so the two cannot drift
        on what counts as STALE or DIRTY, only on what they compare against.
        """
        measured = ModelProductCloneResolution(
            repo_root=repo_root,
            freshness=EnumProductCloneFreshness.FRESH,
            head_sha=head_sha,
            upstream_ref=upstream_ref,
            comparison_sha=comparison_sha,
            comparison_pinned=comparison_pinned,
            behind_count=behind,
        )
        if behind > 0:
            return measured.model_copy(
                update={"freshness": EnumProductCloneFreshness.STALE}
            )

        # Tracked-file dirt only: untracked build artefacts and caches are
        # present in every canonical clone and are not a misattribution risk,
        # while a modified tracked file means the executed tree is no commit
        # at all and ``head_sha`` would name something that was not run.
        rc, porcelain, stderr = run_git(
            cwd_path, "status", "--porcelain", "--untracked-files=no"
        )
        if rc != 0:
            return measured.model_copy(
                update={
                    "freshness": EnumProductCloneFreshness.UNKNOWN,
                    "detail": f"git status failed: {stderr or f'exit {rc}'}",
                }
            )
        if porcelain:
            lines = porcelain.splitlines()
            names = ", ".join(line.strip().split(None, 1)[-1] for line in lines[:5])
            more = f" (+{len(lines) - 5} more)" if len(lines) > 5 else ""
            return measured.model_copy(
                update={
                    "freshness": EnumProductCloneFreshness.DIRTY,
                    "detail": f"{len(lines)} tracked path(s) modified: {names}{more}",
                }
            )
        return measured

    @staticmethod
    def _read(run_git: GitRunner, repo_dir: Path, *args: str) -> str:
        """The stripped stdout of one git command, empty when it failed."""
        answer = run_git(repo_dir, *args)
        return str(answer[1]).strip() if answer[0] == 0 else ""


__all__ = [
    "CHECK_TREE_COPY_FAILED_MARKER",
    "CHECK_TREE_OFF_DEFAULT_MARKER",
    "HandlerCheckTree",
]
