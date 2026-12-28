# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The document a set of ``merged_change_runners`` must satisfy (OMN-28283).

The reader's model takes an empty runner list and two rows for one change; either way a change loses its declared line
with no error. A set refuses both. The reader's model is unchanged.
"""

from __future__ import annotations

from collections import Counter

from pydantic import model_validator

from omnimarket.nodes.node_merged_change_reading_effect.models.model_merged_change_reading_run import (
    ModelMcrRunnerOverlay,
)


class ModelMcrRunnerDocument(ModelMcrRunnerOverlay):
    """The runner overlay with at least one runner and one row per change."""

    @model_validator(mode="after")
    def _one_line_per_change(self) -> ModelMcrRunnerDocument:
        if not self.runners:
            raise ValueError("runners is empty: every change would lose its line")
        counts = Counter((row.repo, row.number) for row in self.runners)
        twice = sorted(
            f"{repo}#{number}" for (repo, number), n in counts.items() if n > 1
        )
        if twice:
            raise ValueError(f"changes declared twice: {twice}")
        return self


__all__ = ["ModelMcrRunnerDocument"]
