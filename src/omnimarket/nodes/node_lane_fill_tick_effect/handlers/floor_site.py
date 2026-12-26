# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The site of a ticket that declares none, and whether a change for it has merged (OMN-28116 AC8).

Pure: the effect hands in each repository's tree, shrink-only paths and commits at its base branch. The rungs, in order: a
repository path the ticket text names, a file changed by a commit citing the ticket, a node package the text names, a file
name exactly one file carries. A path in a shrink-only baseline is taken only when no other path resolves. A path or name
that two repositories carry, with the text naming neither or both, resolves nothing.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator, Sequence

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    declare_row_site,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelSiteRepo,
)

_PATH = re.compile(
    r"(?<![\w./-])(?:(?P<repo>[\w-]+)@[\w.-]+:)?(?P<path>(?:[\w.-]+/)+[\w.-]+\.\w+)(?![\w/])"
)
_TICKET = re.compile(r"(?<![\w-])OMN-\d+")
_NODE = re.compile(r"(?<![\w-])node_[a-z0-9_]*[a-z0-9](?![\w-])")
_NODE_CONTRACT = re.compile(r"(?:^|/)nodes/(?P<node>node_\w+)/contract\.yaml$")
_FILE_NAME = re.compile(
    r"(?<![\w./-])[\w-][\w.-]*\.(?:py|sh|yaml|yml|toml|json|ts|tsx|md)(?![\w/])"
)
#: A commit of one of these types changes no behaviour, as the runner's merged-implementation rule has it.
_NO_BEHAVIOUR = re.compile(r"^(?:test|docs|chore|ci|build|style)(?:\([^)]*\))?!?:")
#: Files a merge carries as its record or generates; never the site of a change.
_RECORD_ROOTS = ("contracts/", "docs/", "config/test_file_durations", ".onex_ratchets/")
_CODE_SUFFIXES = (".py", ".sh", ".ts", ".tsx", ".js")


def _is_test(path: str) -> bool:
    return path.startswith("tests/") or "/tests/" in path


def _rank(path: str) -> int:
    """Among the files one commit changed: source code, then other files, then tests."""
    if _is_test(path):
        return 2
    return 0 if path.endswith(_CODE_SUFFIXES) else 1


def _is_record(path: str) -> bool:
    return path.startswith(_RECORD_ROOTS) or path.endswith(".lock")


class SiteIndex:
    """One pass's repositories, indexed once for every ticket."""

    def __init__(self, repos: Sequence[ModelSiteRepo]) -> None:
        self.repos = {repo.repo: repo for repo in repos}
        self.nodes: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
        self.names: defaultdict[str, list[tuple[str, str]]] = defaultdict(list)
        for repo in repos:
            for path in sorted(repo.tree):
                self.names[path.rpartition("/")[2]].append((repo.repo, path))
                if found := _NODE_CONTRACT.search(path):
                    self.nodes[found["node"]].append((repo.repo, path))
        # Indexed once: a scan of every subject for every ticket cost most of the derivation's time (AC8).
        self.cited: defaultdict[str, list[tuple[str, str, tuple[str, ...]]]] = (
            defaultdict(list)
        )
        for repo in repos:
            for commit in repo.commits:
                for ticket in dict.fromkeys(_TICKET.findall(commit.subject)):
                    self.cited[ticket].append((repo.repo, commit.subject, commit.paths))

    def _citing(self, ticket: str) -> Sequence[tuple[str, str, tuple[str, ...]]]:
        """``(repo, subject, paths)`` of each commit whose subject cites the ticket, newest first per repository."""
        return self.cited.get(ticket, ())

    def absent_at_base(self, declared: str) -> bool:
        """Whether ``<repo>@<base>:<path>`` names a path its base, as read this pass, does not hold.

        A repository or base this pass did not read proves nothing, so it is not absent.
        """
        name, _, rest = declared.partition("@")
        base, _, path = rest.partition(":")
        repo = self.repos.get(name)
        return repo is not None and repo.base == base and path not in repo.tree

    def merged_change(self, ticket: str) -> bool:
        return any(
            not _NO_BEHAVIOUR.match(subject)
            and any(not _is_record(p) and not _is_test(p) for p in paths)
            for _, subject, paths in self._citing(ticket)
        )

    def site(self, ticket: str, title: str, description: str) -> str:
        """``<repo>@<base>:<path>``, or empty when no rung resolves."""
        text = f"{title}\n{description}"
        named = {
            name
            for name in self.repos
            if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text)
        }
        candidates = [
            *sorted(self._paths(text, named), key=lambda c: _is_test(c[1])),
            *sorted(
                (
                    (repo, path)
                    for repo, _, paths in self._citing(ticket)
                    for path in paths
                    if not _is_record(path)
                ),
                key=lambda c: _rank(c[1]),
            ),
            *self._unique(_NODE.findall(text), self.nodes, named),
            *self._unique(_FILE_NAME.findall(text), self.names, named),
        ]
        for take_shrink_only in (False, True):
            for name, path in candidates:
                repo = self.repos[name]
                if not take_shrink_only and path in repo.baseline:
                    continue
                decision = declare_row_site(
                    "", path, None, name, self._tree, base=repo.base
                )
                if decision.kind == "site":
                    return decision.line.removeprefix("fix-site: ")
        return ""

    def _tree(self, repo: str, _base: str) -> frozenset[str]:
        return self.repos[repo].tree

    def _paths(self, text: str, named: set[str]) -> Iterator[tuple[str, str]]:
        for found in _PATH.finditer(text):
            path, scope = found["path"], found["repo"]
            head, _, tail = path.partition("/")
            if scope is None and head in self.repos:
                scope, path = head, tail
            holders = [
                (name, path)
                for name, repo in self.repos.items()
                if path in repo.tree and scope in (None, name)
            ]
            yield from _one_repo(holders, named)

    def _unique(
        self,
        words: Sequence[str],
        index: dict[str, list[tuple[str, str]]],
        named: set[str],
    ) -> Iterator[tuple[str, str]]:
        for word in dict.fromkeys(words):
            yield from _one_repo(index.get(word, []), named)


def _one_repo(holders: list[tuple[str, str]], named: set[str]) -> list[tuple[str, str]]:
    """The one file meant: the only holder, or the only one in a repository the text names."""
    if len(holders) > 1:
        holders = [each for each in holders if each[0] in named]
    return holders if len(holders) == 1 else []


__all__ = ["SiteIndex"]
