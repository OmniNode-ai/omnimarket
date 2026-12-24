# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative quiet job report effect."""

from omnibase_core.nodes.node_effect import NodeEffect


class NodeQuietJobReportEffect(NodeEffect):
    """All work is routed by contract.yaml to HandlerQuietJobReport."""
