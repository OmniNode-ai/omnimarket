# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative quiet-job report effect (OMN-28248)."""

from omnibase_core.nodes.node_effect import NodeEffect


class NodeQuietJobReportEffect(NodeEffect):
    """Reading the declared job records is routed by contract.yaml to the handler."""
