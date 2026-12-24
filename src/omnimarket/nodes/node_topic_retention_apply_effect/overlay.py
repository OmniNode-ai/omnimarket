# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings of node_topic_retention_apply_effect: every limit is a settings store value, none is in code.

The record ``node_topic_retention_apply_effect`` is read from the settings store. No overlay clone or
resolver root is opened, so a stale file never supplies a limit; a process that declares no store reads a root
it names in ``ONEX_SKILL_OVERLAY_ROOTS``. The package ships ``overlay.example.yaml`` with synthetic values.
Nothing here has a default: an absent record or key refuses the load and names it.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.node_overlay_reader import (
    DECLARED_STORE,
    OverlayStoreChoice,
    load_structured_overlay,
)

NODE_NAME = "node_topic_retention_apply_effect"


class ModelTopicRetentionSetting(BaseModel):
    """What one topic is to keep. ``retention_bytes`` is the broker's per-partition limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(min_length=1, pattern=r"^[A-Za-z0-9._-]+$")
    retention_bytes: int = Field(gt=0)
    retention_ms: int = Field(gt=0)


class ModelTopicRetentionOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The bus lane whose declared broker and stored login the admin client uses.
    bus_lane: str = Field(min_length=1)
    #: The broker's public metrics page, which carries the data volume's size and free space.
    volume_metrics_url: str = Field(pattern=r"^https?://[^\s@]+$")
    request_timeout_seconds: int = Field(ge=1)
    topics: tuple[ModelTopicRetentionSetting, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _topics_once(self) -> ModelTopicRetentionOverlay:
        names = [setting.topic for setting in self.topics]
        if len(names) != len(set(names)):
            raise ValueError("a topic is declared twice")
        return self


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    store: OverlayStoreChoice | ProtocolOverlayStore = DECLARED_STORE,
) -> ModelTopicRetentionOverlay:
    return load_structured_overlay(
        NODE_NAME,
        ModelTopicRetentionOverlay,
        environ,
        store=store,
        files=False,
    )


__all__ = [
    "NODE_NAME",
    "ModelTopicRetentionOverlay",
    "ModelTopicRetentionSetting",
    "load_overlay",
]
