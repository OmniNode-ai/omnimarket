# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for node_morning_tick_verdict_compute."""

from pathlib import Path

from .handlers.handler_morning_tick_verdict import HandlerMorningTickVerdict


class NodeMorningTickVerdictCompute(HandlerMorningTickVerdict):
    """Contract-defined verdict of one morning tick fire."""

    contract_path = Path(__file__).with_name("contract.yaml")
