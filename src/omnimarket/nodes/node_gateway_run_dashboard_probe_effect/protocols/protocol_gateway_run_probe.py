# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Port of the gateway run dashboard probe: what grades one run."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_gateway_run_dashboard_probe_effect.models.model_gateway_run_dashboard_probe import (
    ModelProbeReading,
)


class ProtocolGatewayRunProber(Protocol):
    @property
    def gateway(self) -> str: ...

    def run_probe(self) -> ModelProbeReading: ...
