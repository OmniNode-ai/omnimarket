# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Release a landing worker lease: the five release writes under one idempotent lease key, and discard a result."""

from pathlib import Path

from .handlers.handler_pr_landing_worker_release import HandlerPrLandingWorkerRelease


class NodePrLandingWorkerReleaseEffect(HandlerPrLandingWorkerRelease):
    """ONEX entry point for the handler."""

    contract_path = Path(__file__).with_name("contract.yaml")


__all__ = ["HandlerPrLandingWorkerRelease", "NodePrLandingWorkerReleaseEffect"]
