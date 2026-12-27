# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Statement rule for tables without row security (OMN-15797)."""

from .handlers.handler_rls_read_tenant_seam_check import HandlerRlsReadTenantSeamCheck


class NodeRlsReadTenantSeamCheckEffect(HandlerRlsReadTenantSeamCheck):
    """ONEX entrypoint for the statement rule."""


__all__ = ["HandlerRlsReadTenantSeamCheck", "NodeRlsReadTenantSeamCheckEffect"]
