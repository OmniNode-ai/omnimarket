# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How the open pull requests of a repository stand to the new branch, read in a fixed number of git processes (OMN-19998).

The guard needs three facts about every open pull request: which commits its branch may stand at, which of them the
new branch contains, and which of them contain the new branch. It used to start one git process for each fact, about
thirteen for each open pull request. With 195 open pull requests that was more than 2,500 processes: 9 seconds on a
quiet host with a clean clone, and more than 400 on a busy one whose clone held 468 packs, where callers gave up
before the command was sent (2026-12-26). Each read here is one process per checkout, whatever the number of pull
requests:

* ``git for-each-ref`` for the remote branch tips,
* ``git cat-file --batch-check`` for the commits a checkout holds,
* ``git rev-list <tips> --not <head>`` for the tips the head does not contain,
* ``git rev-list --ancestry-path <tips> --not <head>`` for the tips that descend from the head.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Final

__all__ = ["BranchLineage", "LineageUnreadableError", "held_commits"]

_REMOTE: Final[str] = "refs/remotes/origin/"

RunGit = Callable[..., str | None]


class LineageUnreadableError(Exception):
    """A checkout holds the commits and git did not answer how they stand to each other."""


def _unread(repo_dir: Path, what: str) -> None:
    """Raise when a checkout did not answer; a directory that is no checkout has nothing to answer."""
    here = repo_dir.resolve()
    if any((folder / ".git").exists() for folder in (here, *here.parents)):
        raise LineageUnreadableError(f"git did not answer in {repo_dir} {what}")


def held_commits(git: RunGit, repo_dir: Path, shas: Iterable[str]) -> frozenset[str]:
    """The shas among ``shas`` that ``repo_dir`` holds as commits; none when it is no checkout."""
    asked = sorted({sha for sha in shas if sha})
    if not asked:
        return frozenset()
    text = git(
        repo_dir,
        "cat-file",
        "--batch-check=%(objectname) %(objecttype)",
        stdin="".join(f"{sha}\n" for sha in asked),
    )
    if text is None:
        _unread(repo_dir, "which commits it holds")
    held = {
        line.split(" ")[0]
        for line in (text or "").splitlines()
        if line.endswith(" commit")
    }
    return frozenset(sha for sha in asked if sha in held)


class BranchLineage:
    """The tips of the open pull requests, and which of them ``head`` contains or is contained by.

    Each checkout answers for the commits it holds, and a relation one checkout shows is a relation, as with one
    ``git merge-base --is-ancestor`` per checkout.
    """

    def __init__(
        self,
        git: RunGit,
        dirs: Iterable[Path | None],
        head: str | None,
        recorded: Iterable[tuple[str, str]],
    ) -> None:
        """``recorded`` is each pull request's recorded head sha and its branch name."""
        self._git = git
        self._dirs = tuple(d for d in dirs if d is not None and d.is_dir())
        self._branches = tuple(self._remote_tips(d) for d in self._dirs)
        self.contained: frozenset[str] = frozenset()
        self.containing: frozenset[str] = frozenset()
        if head:
            tips = {tip for sha, ref in recorded for tip in self.tips(sha, ref)}
            self._relate(head, tips - {head})

    def tips(self, sha: str, head_ref: str) -> tuple[str, ...]:
        """A pull request's head as it was recorded, then its branch's tip as each checkout holds it now.

        The watcher ticks every five minutes, so a push since then moves the branch past the recorded sha.
        """
        found = [sha] if sha else []
        for branches in self._branches:
            tip = branches.get(head_ref)
            if tip and tip not in found:
                found.append(tip)
        return tuple(found)

    def _remote_tips(self, repo_dir: Path) -> dict[str, str]:
        text = self._git(
            repo_dir,
            "for-each-ref",
            "--format=%(objectname) %(refname)",
            _REMOTE,
            stdin="",
        )
        if text is None:
            _unread(repo_dir, "where its remote branches stand")
        pairs = (line.partition(" ") for line in (text or "").splitlines())
        return {ref.removeprefix(_REMOTE): sha for sha, _, ref in pairs}

    def _relate(self, head: str, tips: set[str]) -> None:
        contained: set[str] = set()
        containing: set[str] = set()
        for repo_dir in self._dirs:
            held = held_commits(self._git, repo_dir, {head, *tips})
            known = held - {head}
            if head not in held or not known:
                continue
            contained |= known - self._beyond(repo_dir, head, known)
            containing |= known & self._beyond(repo_dir, head, known, "--ancestry-path")
        self.contained = frozenset(contained)
        self.containing = frozenset(containing)

    def _beyond(
        self, repo_dir: Path, head: str, tips: Iterable[str], *options: str
    ) -> frozenset[str]:
        """The commits ``tips`` reach and ``head`` does not; with ``--ancestry-path`` only those that descend from ``head``."""
        text = self._git(
            repo_dir,
            "rev-list",
            *options,
            "--stdin",
            stdin="".join(f"{tip}\n" for tip in sorted(tips)) + f"^{head}\n",
        )
        if text is None:
            raise LineageUnreadableError(
                f"git did not answer in {repo_dir} which open pull requests contain or follow the branch"
            )
        return frozenset(text.split())
