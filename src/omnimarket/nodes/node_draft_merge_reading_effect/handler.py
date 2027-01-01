# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read what merging each draft into its base would still change.

Three readings per draft, all from a local clone and none by a model:

1. the merged tree of base and head against the base tree;
2. for every hunk of merge-base..head, whether its result is already on the base;
3. whether a newer draft of the same repository and ticket touches the same files.

Git writes merge results to a scratch object directory, with the clone's objects as an
alternate, so the clone is only read. A hunk counts as on the base only when its
resulting lines appear there as one block; a doubtful hunk counts as not on the base.
Nothing is closed, readied or otherwise changed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path

from .models import (
    EnumDraftMergeReading,
    ModelDraftMergeReadingRequest,
    ModelDraftMergeReadingResult,
    ModelDraftMergeRow,
    ModelDraftUnderReading,
)


class _GitUnreadError(Exception):
    pass


class _Repo:
    def __init__(self, clone: Path, scratch: Path) -> None:
        self._clone = clone
        # A built environment, never the caller's: an inherited GIT_DIR overrides -C.
        self._env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1"}
        common = Path(self.git("rev-parse", "--git-common-dir").strip())
        objects = (clone / common / "objects").resolve()
        own = (scratch / clone.name).resolve()
        own.mkdir(parents=True, exist_ok=True)
        self._env = {
            **self._env,
            "GIT_OBJECT_DIRECTORY": str(own),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(objects),
        }
        self._trees: dict[str, dict[str, tuple[str, str]]] = {}

    def git(self, *args: str, ok: tuple[int, ...] = (0,)) -> str:
        binary = shutil.which("git") or "git"
        done = subprocess.run(
            [binary, "-C", str(self._clone), "-c", "core.quotePath=false", *args],
            capture_output=True,
            env=self._env,
            check=False,
        )
        if done.returncode not in ok:
            error = done.stderr.decode("utf-8", "replace").strip()[:200]
            raise _GitUnreadError(f"git {args[0]} exit {done.returncode}: {error}")
        return done.stdout.decode("utf-8", "surrogateescape")

    def entries(self, commit: str, paths: list[str]) -> dict[str, tuple[str, str]]:
        """path -> (mode, object id) at commit; a path absent there has no key."""
        known = self._trees.get(commit)
        if known is None:
            known = {}
            for item in self.git("ls-tree", "-r", "-z", commit).split("\0"):
                if item:
                    meta, _, path = item.partition("\t")
                    mode, _, oid = meta.split()
                    known[path] = (mode, oid)
            self._trees[commit] = known
        return {p: known[p] for p in paths if p in known}


def split_hunks(patch: str) -> list[tuple[list[str], list[str]]]:
    """(lines before, lines after) for each hunk of a one-file unified diff."""
    hunks: list[tuple[list[str], list[str]]] = []
    inside = False
    for line in patch.split("\n"):
        if line.startswith("@@"):
            hunks.append(([], []))
            inside = True
        elif inside and line[:1] in (" ", "-", "+"):
            before, after = hunks[-1]
            if line[0] != "+":
                before.append(line[1:])
            if line[0] != "-":
                after.append(line[1:])
    return hunks


def _block(lines: list[str]) -> str:
    return "\n" + "\n".join(lines) + "\n"


def hunk_on_base(before: list[str], after: list[str], base_text: str) -> bool:
    """True only when the result of the hunk is on the base and its start is not."""
    if not after:
        return False
    haystack = "\n" + base_text.rstrip("\n") + "\n"
    wanted, original = _block(after), _block(before)
    if wanted not in haystack:
        return False
    return not before or original not in haystack or original in wanted


def _count_hunks(
    repo: _Repo, base: str, head: str, merge_base: str, files: list[str]
) -> tuple[int, int]:
    at_base = repo.entries(base, files)
    at_head = repo.entries(head, files)
    total = present = 0
    for path in files:
        patch = repo.git(
            "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "-U3",
            merge_base, head, "--", f":(literal){path}",
        )  # fmt: skip
        hunks = split_hunks(patch)
        count = len(hunks) or 1  # binary, mode-only and empty-file changes
        total += count
        if at_base.get(path) == at_head.get(path):
            present += count
            continue
        base_entry, head_entry = at_base.get(path), at_head.get(path)
        if not hunks or base_entry is None or head_entry is None:
            continue
        if base_entry[0] == "160000":
            continue
        base_text = repo.git("cat-file", "blob", base_entry[1])
        present += sum(hunk_on_base(b, a, base_text) for b, a in hunks)
    return total, present


def read_draft(repo: _Repo, draft: ModelDraftUnderReading) -> ModelDraftMergeRow:
    base = repo.git(
        "rev-parse", "--verify", f"refs/remotes/origin/{draft.base_ref}"
    ).strip()
    head = repo.git("rev-parse", "--verify", f"{draft.head_sha}^{{commit}}").strip()
    merge_base = repo.git("merge-base", base, head).strip()
    files = [
        p
        for p in repo.git("diff", "--no-renames", "--name-only", "-z", merge_base, head).split("\0")
        if p
    ]  # fmt: skip
    merged = repo.git(
        "merge-tree", "--write-tree", "--name-only", "--no-messages", base, head, ok=(0, 1)
    ).split("\n")  # fmt: skip
    tree, conflicts = merged[0], [p for p in merged[1:] if p]
    base_tree = repo.git("rev-parse", f"{base}^{{tree}}").strip()
    total, present = _count_hunks(repo, base, head, merge_base, files)
    merge_files = None
    merge_paths: list[str] = []
    if conflicts:
        all_on_base = total > 0 and present == total
        reading = (
            EnumDraftMergeReading.ALL_ON_BASE
            if all_on_base
            else EnumDraftMergeReading.CONFLICT
        )
        detail = f"{len(conflicts)} files conflict; {present}/{total} hunks on base"
    else:
        changed = repo.git("diff", "--no-renames", "--name-only", "-z", base_tree, tree)
        merge_paths = [p for p in changed.split("\0") if p]
        merge_files = len(merge_paths)
        if tree == base_tree:
            reading = EnumDraftMergeReading.NOTHING
            detail = f"merged tree equals base tree; {present}/{total} hunks on base"
        else:
            reading = EnumDraftMergeReading.CHANGES
            detail = (
                f"merge changes {merge_files} files; {present}/{total} hunks on base"
            )
    return ModelDraftMergeRow(
        repo=draft.repo, number=draft.number, ticket=draft.ticket, reading=reading,
        detail=detail, base_ref=draft.base_ref, base_sha=base, head_sha=head,
        merge_base=merge_base, merge_files=merge_files, conflict_files=len(conflicts),
        hunks=total, hunks_on_base=present, files=tuple(files), merge_paths=tuple(merge_paths),
    )  # fmt: skip


def mark_newer(
    rows: list[ModelDraftMergeRow], created: dict[tuple[str, int], str]
) -> list[ModelDraftMergeRow]:
    """Name, on each row, the newer drafts of its repository and ticket with its files."""
    groups: dict[tuple[str, str], list[ModelDraftMergeRow]] = defaultdict(list)
    for row in rows:
        if row.ticket and row.files:
            groups[(row.repo, row.ticket)].append(row)
    marked: list[ModelDraftMergeRow] = []
    for row in rows:
        mine = set(row.files)
        when = (created.get((row.repo, row.number), ""), row.number)
        newer = [
            other
            for other in groups.get((row.repo, row.ticket), [])
            if (created.get((other.repo, other.number), ""), other.number) > when
        ]
        same = tuple(sorted(o.number for o in newer if mine and set(o.files) == mine))
        covers = tuple(sorted(o.number for o in newer if mine and set(o.files) > mine))
        marked.append(
            row.model_copy(
                update={"newer_same_files": same, "newer_covers_files": covers}
            )
        )
    return marked


class HandlerDraftMergeReading:
    def handle(
        self, request: ModelDraftMergeReadingRequest
    ) -> ModelDraftMergeReadingResult:
        repos: dict[str, _Repo] = {}
        rows: list[ModelDraftMergeRow] = []
        for draft in request.drafts:
            clone = Path(request.clones_root) / request.clone_aliases.get(
                draft.repo, draft.repo
            )
            try:
                if not clone.is_dir():
                    raise _GitUnreadError(
                        "no clone of this repository on the reading host"
                    )
                if draft.repo not in repos:
                    repos[draft.repo] = _Repo(clone, Path(request.scratch_dir))
                if not draft.head_sha or not draft.base_ref:
                    raise _GitUnreadError("head or base not in the watcher state")
                rows.append(read_draft(repos[draft.repo], draft))
            except _GitUnreadError as error:
                rows.append(
                    ModelDraftMergeRow(
                        repo=draft.repo,
                        number=draft.number,
                        ticket=draft.ticket,
                        reading=EnumDraftMergeReading.UNREAD,
                        detail=str(error),
                        base_ref=draft.base_ref,
                        head_sha=draft.head_sha,
                    )
                )
        created = {(d.repo, d.number): d.created_at for d in request.drafts}
        return ModelDraftMergeReadingResult(rows=tuple(mark_newer(rows, created)))
