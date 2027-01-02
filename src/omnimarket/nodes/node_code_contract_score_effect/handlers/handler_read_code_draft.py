# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The diff of one worktree, with a failed git read surfaced (OMN-28279)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from omnimarket.models.model_code_job_diff_facts import (
    DiffFacts,
)


class HandlerReadCodeDraft:
    """Read both Git listings and the patch without touching the index."""

    @staticmethod
    def _decode_names(raw: bytes) -> tuple[tuple[str, ...], bool]:
        names: list[str] = []
        complete = True
        for part in raw.split(b"\0"):
            if not part:
                continue
            try:
                names.append(part.decode("utf-8"))
            except UnicodeDecodeError:
                complete = False
        return tuple(names), complete

    def handle(
        self, root: Path, env: dict[str, str]
    ) -> tuple[str, DiffFacts, tuple[str, ...]]:
        """Tracked changes against HEAD, then each untracked file as an addition.

        Read only: the index is never touched. A failed read is returned
        beside the available patch and path evidence.
        """
        git = ["git", "-C", str(root)]
        failed: list[str] = []
        tracked = subprocess.run(
            [*git, "diff", "--no-color", "HEAD"],
            capture_output=True,
            env=env,
            text=True,
            check=False,
        )
        if tracked.returncode != 0:
            failed.append(f"git diff HEAD exited {tracked.returncode}")
        names = subprocess.run(
            [*git, "diff", "--no-renames", "--name-only", "-z", "HEAD"],
            capture_output=True,
            env=env,
            check=False,
        )
        if names.returncode != 0:
            failed.append(f"git diff --name-only exited {names.returncode}")
        tracked_paths, names_complete = self._decode_names(names.stdout)
        listed = subprocess.run(
            [*git, "ls-files", "-o", "--exclude-standard", "-z"],
            capture_output=True,
            env=env,
            check=False,
        )
        if listed.returncode != 0:
            failed.append(f"git ls-files exited {listed.returncode}")
        parts = [tracked.stdout]
        added: list[str] = []
        complete = names_complete
        for raw in sorted(u for u in listed.stdout.split(b"\0") if u):
            try:
                rel = raw.decode("utf-8")
            except UnicodeDecodeError:
                complete = False
                continue
            added.append(rel)
            # --no-index exits 1 when the files differ, which they always do here.
            added_diff = subprocess.run(
                [*git, "diff", "--no-color", "--no-index", "--", "/dev/null", rel],
                capture_output=True,
                env=env,
                text=True,
                check=False,
            )
            if added_diff.returncode not in (0, 1):
                failed.append(f"git diff --no-index exited {added_diff.returncode}")
            parts.append(added_diff.stdout)
        facts = DiffFacts(
            tracked_paths=tracked_paths,
            added_paths=tuple(added),
            reads_complete=not failed and complete,
            bytes_omitted=False,
        )
        return "".join(parts), facts, tuple(failed)
