# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The newest merge of a ticket in each repository, not only the newest of all (OMN-28339).

The node ticket closer's ``GitCloneMergeReader`` answers with one merge per ticket and is
frozen (OMN-27518), so the per-repository reading the Temporal closer needs lives here and
reuses its clone and log reads, one read for each listed repository.
"""

from __future__ import annotations

import subprocess
from contextlib import suppress
from pathlib import Path

from omnimarket.handlers.handler_own_checkout import remote_ref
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
        """One git read of a clone, in the time limit and environment the merge reads use."""
        return cls._git(clone, *args)

    def merges_by_repository(self, ticket_id: str) -> dict[str, tuple[str, str]]:
        """The (clone path, merge sha) of the id's newest merge in each repository,
        the newest of them first.

        ``unread_repositories`` then names every repository not read: one with no
        clone of its own (git would answer for a repository around the folder),
        one whose log failed and one whose read passed its time limit.
        """
        held: list[tuple[int, str, str, Path]] = []
        unread: list[str] = []
        for repository in self._overlay.pr_repositories:
            clone = clone_path(self._home, repository)
            index = None
            with suppress(subprocess.TimeoutExpired):
                # A missing folder fails here; in a folder that is no clone of its
                # own, git climbs to a repository around it and prints the path up.
                root = self._git(clone, "rev-parse", "--show-cdup")
                if not (root.returncode or root.stdout.strip()):
                    index = self._index(clone, remote_ref(repository.default_branch))
            if index is None:
                unread.append(repository.name)
            elif ticket_id in index:
                when, sha = index[ticket_id]
                held.append((when, repository.name, sha, clone))
        self.unread_repositories = tuple(unread)
        held.sort(key=lambda item: item[0], reverse=True)
        return {name: (str(clone), sha) for _, name, sha, clone in held}
