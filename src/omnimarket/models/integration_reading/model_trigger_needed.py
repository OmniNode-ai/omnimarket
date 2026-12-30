# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repeated gap becomes one queue line (OMN-22478).

A reading lane can only observe. When a change's gap text is the same in two consecutive passes, reading it a third
time moves nothing: the step the gap names (a trigger) has no owner. The pass hands the previous and the current
readings to ``HandlerTriggerNeeded``, which answers one ``trigger needed: <step>`` line per such change and the keys
the next reading batch leaves out.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.integration_reading.model_integration_reading import (
    ModelIntegrationReading,
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelTriggerNeededRequest(_Frozen):
    """Two consecutive passes' readings, and the changes that already carry a trigger line."""

    previous: tuple[ModelIntegrationReading, ...]
    current: tuple[ModelIntegrationReading, ...]
    already_queued: tuple[str, ...] = ()


class ModelTriggerLine(_Frozen):
    """One queue line for one change."""

    key: str
    line: str


class ModelTriggerNeededResult(_Frozen):
    """The new queue lines, the changes the next batch leaves out, and the keys it reads."""

    trigger_lines: tuple[ModelTriggerLine, ...]
    excluded: tuple[str, ...]
    next_batch: tuple[str, ...]


__all__ = [
    "ModelTriggerLine",
    "ModelTriggerNeededRequest",
    "ModelTriggerNeededResult",
]
