# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the decision says about one host of the source that lists expected hosts (OMN-28247)."""

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.nodes.node_capture_silence_watch_effect.models.enum_capture_watch_state import (
    EnumCaptureWatchState,
)


class ModelHostFinding(BaseModel):
    """``newest_at`` and ``age_seconds`` are both None for a host without any event."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    host: str
    state: EnumCaptureWatchState
    newest_at: AwareDatetime | None
    age_seconds: float | None
    expected: bool
