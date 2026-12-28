# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The newest merge of a ticket in each repository, not only the newest of all (OMN-28339).

The node ticket closer's ``GitCloneMergeReader`` answers with one merge per ticket and is
frozen (OMN-27518), so the per-repository reading the Temporal closer needs lives here and
reuses its clone, log and process bound.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    GitCloneMergeReader,
)


class RepositoryMergeReader(GitCloneMergeReader):
    """A merge reader that answers per repository and names every one it did not read."""

    @classmethod
    def run_git(cls, clone: Path, *args: str) -> subprocess.CompletedProcess[str]:
        """One git read of a clone, in the bound and environment the merge reads use."""
        return cls._git(clone, *args)

    def merges_by_repository(self, ticket_id: str) -> dict[str, tuple[str, str]]:
        """The (clone path, merge sha) of the id's newest merge in each repository,
        the newest of them first.

        ``unread_repositories`` then names every repository not read: one with no
        clone, one whose log failed and one past the process bound.
        """
        held: list[tuple[int, str, str, Path]] = []
        unread: list[str] = []
        spawned = 0
        for repository in self._overlay.pr_repositories:
            clone = clone_path(self._home, repository)
            index = None
            if clone.is_dir() and spawned < self._max_git_processes:
                spawned += 1
                try:
                    index = self._index(clone, f"origin/{repository.default_branch}")
                except subprocess.TimeoutExpired:
                    index = None
            if index is None:
                unread.append(repository.name)
            elif ticket_id in index:
                when, sha = index[ticket_id]
                held.append((when, repository.name, sha, clone))
        self.unread_repositories = tuple(unread)
        held.sort(key=lambda item: item[0], reverse=True)
        return {name: (str(clone), sha) for _, name, sha, clone in held}
