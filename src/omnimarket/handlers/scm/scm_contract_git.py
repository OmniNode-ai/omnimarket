# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The git side of a contract heal over a local canonical clone (OMN-27684).

It reads the conflicting files of a PR head against its base with ``git merge-tree``, then builds the merge commit in a
temporary detached worktree of the clone and pushes it to the PR branch. The repository's own commit and pre-push hooks
run; the commit and the push each have their own time limit and are killed with their whole process group past it.
The push is a plain push of the head that was read, so a branch that moved meanwhile refuses it (``head-moved``).
"""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from omnimarket.models.model_contract_heal_conflict import (
    HOOKS_KILLED,
    ConflictedFile,
)

# run under env(1): drop the variables that would point git at another repository than cwd, and never prompt
_GIT_ENV = (
    "env",
    *("-u", "GIT_DIR"),
    *("-u", "GIT_WORK_TREE"),
    *("-u", "GIT_INDEX_FILE"),
    *("-u", "GIT_COMMON_DIR"),
    "GIT_MERGE_AUTOEDIT=no",
    "GIT_TERMINAL_PROMPT=0",
)
_PREPARE_RE = re.compile(r"run:\s*(\S.*?\s--prepare\s+\S+)")


def _run(
    argv: Sequence[str], cwd: Path, timeout: float
) -> subprocess.CompletedProcess[str] | None:
    """Run in its own process group; None when it ran past ``timeout`` and the group was killed."""
    proc = subprocess.Popen(
        [*_GIT_ENV, *argv],
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return None
    return subprocess.CompletedProcess(list(argv), proc.returncode, out, err)


class LocalCloneContractGit:
    """``ContractGitPort`` over the canonical clones under ``repos_root``."""

    def __init__(
        self,
        repos_root: Path,
        *,
        read_timeout_s: float,
        commit_timeout_s: float,
        push_timeout_s: float,
    ) -> None:
        self.repos_root = repos_root
        self.read_timeout_s = read_timeout_s
        self.commit_timeout_s = commit_timeout_s
        self.push_timeout_s = push_timeout_s

    def _git(
        self, cwd: Path, *args: str, ok: tuple[int, ...] = (0,)
    ) -> subprocess.CompletedProcess[str]:
        res = _run(("git", *args), cwd, self.read_timeout_s)
        if res is None:
            raise RuntimeError(f"git {args[0]} ran past {self.read_timeout_s:g}s")
        if res.returncode not in ok:
            raise RuntimeError(
                f"git {args[0]} exited {res.returncode}: {res.stderr.strip()[-200:]}"
            )
        return res

    def _clone(self, subject: str) -> Path:
        clone = self.repos_root / subject.partition("#")[0]
        if not (clone / ".git").exists():
            raise RuntimeError(f"no canonical clone at {clone}")
        return clone

    def conflicts(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> Sequence[ConflictedFile]:
        clone = self._clone(subject)
        self._git(clone, "fetch", "--quiet", "origin", head_ref, base)
        base_ref = f"origin/{base}"
        tree = self._git(
            clone,
            "merge-tree",
            "--write-tree",
            "--name-only",
            "--no-messages",
            "-z",
            head,
            base_ref,
            ok=(0, 1),
        )
        if tree.returncode == 0:
            return []
        paths = [p for p in tree.stdout.split("\0")[1:] if p]
        ancestor = self._git(clone, "merge-base", head, base_ref).stdout.strip()
        return [
            ConflictedFile(
                path,
                self._show(clone, ancestor, path),
                self._show(clone, head, path),
                self._show(clone, base_ref, path),
            )
            for path in dict.fromkeys(paths)
        ]

    def base_touches(
        self, subject: str, old_base: str, new_base: str, head: str
    ) -> bool | None:
        """Whether ``old_base..new_base`` changed a file ``head`` changes; None when git cannot read one side."""
        try:
            clone = self._clone(subject)
            fork = self._git(clone, "merge-base", new_base, head).stdout.strip()
            advanced = self._git(clone, "diff", "--name-only", old_base, new_base)
            changed = self._git(clone, "diff", "--name-only", fork, head)
        except RuntimeError:
            return None
        return bool(set(advanced.stdout.split()) & set(changed.stdout.split()))

    def _show(self, clone: Path, rev: str, path: str) -> str:
        """The file at ``rev``, empty when that side has none."""
        res = self._git(clone, "show", f"{rev}:{path}", ok=(0, 128))
        return res.stdout if res.returncode == 0 else ""

    def push_merge(
        self,
        subject: str,
        head_ref: str,
        head: str,
        base: str,
        merged: Mapping[str, str],
    ) -> tuple[str, str]:
        clone = self._clone(subject)
        live = self._git(clone, "rev-parse", f"origin/{head_ref}").stdout.strip()
        if live != head:
            return "head-moved", f"{head_ref} is at {live[:12]}, not {head[:12]}"
        with tempfile.TemporaryDirectory(prefix="contract-heal-") as tmp:
            tree = Path(tmp) / "tree"
            self._git(clone, "worktree", "add", "--quiet", "--detach", str(tree), head)
            try:
                return self._commit_and_push(tree, head_ref, base, merged)
            finally:
                self._git(clone, "worktree", "remove", "--force", str(tree))

    def _commit_and_push(
        self, tree: Path, head_ref: str, base: str, merged: Mapping[str, str]
    ) -> tuple[str, str]:
        self._git(tree, "merge", "--no-commit", "--no-ff", f"origin/{base}", ok=(0, 1))
        for path, text in merged.items():
            (tree / path).write_text(text, encoding="utf-8")
        self._git(tree, "add", "--", *merged)
        left = self._git(tree, "diff", "--name-only", "--diff-filter=U").stdout.split()
        if left:
            return "refused", f"still conflicting: {', '.join(left)}"[:200]
        done = _run(("git", "commit", "--no-edit"), tree, self.commit_timeout_s)
        if done is None:
            return "refused", f"{HOOKS_KILLED} {self.commit_timeout_s:g}s; killed"
        if done.returncode != 0:
            raise RuntimeError(
                f"git commit exited {done.returncode}: {(done.stdout + done.stderr).strip()[-200:]}"
            )
        return self._push(tree, head_ref, len(merged))

    def _push(self, tree: Path, head_ref: str, count: int) -> tuple[str, str]:
        argv = ("git", "push", "--quiet", "origin", f"HEAD:refs/heads/{head_ref}")
        killed = (
            "refused",
            f"the push's hooks ran past {self.push_timeout_s:g}s; killed",
        )
        pushed = _run(argv, tree, self.push_timeout_s)
        # a pre-push bootstrap may refuse a new head and name its own prepare command: run it once, then push again
        if (
            pushed is not None
            and pushed.returncode != 0
            and (named := _PREPARE_RE.search(pushed.stderr))
        ):
            prepared = _run(shlex.split(named[1]), tree, self.push_timeout_s)
            if prepared is None:
                return killed
            if prepared.returncode != 0:
                raise RuntimeError(
                    f"{named[1]} exited {prepared.returncode}: {prepared.stderr.strip()[:200]}"
                )
            pushed = _run(argv, tree, self.push_timeout_s)
        if pushed is None:
            return killed
        if pushed.returncode == 0:
            return "healed", f"pushed the merge of {count} contract(s) to {head_ref}"
        err = pushed.stderr.strip()
        if "non-fast-forward" in err or "[rejected]" in err:
            return (
                "head-moved",
                f"{head_ref} moved before the push: {err[-160:]}",
            )
        raise RuntimeError(f"git push exited {pushed.returncode}: {err[:200]}")
