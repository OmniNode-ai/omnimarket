# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Branch-deploy receipt check effect node."""

from .handlers.handler_branch_deploy_receipt_check import (
    HandlerBranchDeployReceiptCheck,
)


class NodeBranchDeployReceiptCheckEffect(HandlerBranchDeployReceiptCheck):
    """ONEX entrypoint for the dev runtime hand-off gate."""


__all__ = ["HandlerBranchDeployReceiptCheck", "NodeBranchDeployReceiptCheckEffect"]
