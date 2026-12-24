# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of node_topic_retention_apply_effect: the broker's topic settings and its data volume."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from omnimarket.nodes.node_topic_retention_apply_effect.models.model_topic_retention import (
    ModelLiveTopicRetention,
    ModelVolumeReading,
)


class TopicRetentionReadError(RuntimeError):
    """A topic's settings or the data volume could not be read; the message is a typed reason."""


class TopicRetentionWriteError(RuntimeError):
    """The broker refused or failed a change; the message is a typed reason."""


class ProtocolTopicRetentionBroker(Protocol):
    def read(self, topics: Sequence[str]) -> Mapping[str, ModelLiveTopicRetention]:
        """The live settings of every named topic; raises ``TopicRetentionReadError``."""
        ...

    def alter(self, topic: str, settings: Mapping[str, int]) -> None:
        """Set exactly the named settings of one topic; raises ``TopicRetentionWriteError``."""
        ...


class ProtocolDataVolume(Protocol):
    def read(self) -> ModelVolumeReading:
        """The broker data volume now; raises ``TopicRetentionReadError``."""
        ...


__all__ = [
    "ProtocolDataVolume",
    "ProtocolTopicRetentionBroker",
    "TopicRetentionReadError",
    "TopicRetentionWriteError",
]
