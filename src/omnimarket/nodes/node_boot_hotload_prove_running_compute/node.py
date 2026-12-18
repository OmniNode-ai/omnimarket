# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the boot and hot-load prove-running read."""

from pathlib import Path

from .handlers.handler_boot_hotload_prove_running import (
    HandlerBootHotloadProveRunning,
)


class NodeBootHotloadProveRunningCompute(HandlerBootHotloadProveRunning):
    """Declarative entry point for the boot and hot-load prove-running read."""

    contract_path = Path(__file__).with_name("contract.yaml")
