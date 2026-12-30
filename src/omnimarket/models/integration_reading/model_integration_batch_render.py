# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mechanical render of one integration batch: one line per reading, no model (OMN-27670).

The batch kind has no model strategy, so this module reads no setting, names no backend and calls nothing. A line
names the repository, number, state, gap class and reading time; a repository name holds no space, so a line splits
back into its fields.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.integration_reading.model_integration_reading import (
    ModelIntegrationReading,
)


class ModelIntegrationBatchRender(BaseModel):
    """One line per reading of the batch, in batch order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def render_reading_line(reading: ModelIntegrationReading) -> str:
    return (
        f"repository={reading.repository} number={reading.number} "
        f"state={reading.state.value} gap_class={reading.gap_class.value} "
        f"read_at={reading.read_at.isoformat()}"
    )


__all__ = ["ModelIntegrationBatchRender", "render_reading_line"]
