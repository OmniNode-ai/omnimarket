# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read of the listed names, without a time bound (OMN-28247)."""

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_capture_silence_watch_effect.models.model_actor_newest import (
    ModelActorNewest,
)


class ModelCaptureNamedObservation(BaseModel):
    """``answered`` marks every name that was asked and answered; it does not come from the event rows."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )
    answered: tuple[str, ...]
    rows: tuple[ModelActorNewest, ...]
