# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request of one read of the broker's metrics."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_broker_load_reading_effect.overlay import (
    ModelBrokerHttpMetricsSource,
    ModelBrokerMetricsSource,
)

__all__ = ["ModelBrokerMetricsRequest"]


class ModelBrokerMetricsRequest(BaseModel):
    """One read of the broker's metrics; ssh_host is empty for the HTTP form."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: ModelBrokerMetricsSource | ModelBrokerHttpMetricsSource
    ssh_host: str = ""
