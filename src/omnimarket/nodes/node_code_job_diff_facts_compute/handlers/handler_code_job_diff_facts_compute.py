# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_code_job_diff_facts_compute."""

from __future__ import annotations

from omnimarket.models.model_code_job_diff_facts import (
    DiffAnswer,
    DiffFacts,
)


class HandlerCodeJobDiffFactsCompute:
    """Handler of the node."""

    def handle(self, facts: DiffFacts) -> DiffAnswer:
        """Report the complete path list and whether the diff was truncated.

        tracked_paths: Paths from the tracked change set against the base with renames expanded to old and new names. Deletions included. NUL-delimited Git path input, decoded strictly in the effect.
        added_paths: Paths of the included untracked files. Preserve exact spellings.
        reads_complete: True only if every required read succeeded, including listing and path decoding.
        bytes_omitted: True if collection or recording cut the diff. This is independent of the downstream commit policy size limit.
        1. Report every distinct path of the recorded changes in sorted order. Preserve both endpoints of any rename. Preserve spaces, tabs, newlines and valid Unicode. Do not parse patch text for paths.
        2. A partial read, a failed read or omitted bytes must never be described as a complete diff. A complete empty diff is distinct from a failed read. Preserve existing error behavior and partial text.
        """
        return DiffAnswer(
            changed_paths=tuple(
                sorted(set(facts.tracked_paths) | set(facts.added_paths))
            ),
            diff_truncated=not facts.reads_complete or facts.bytes_omitted,
        )
