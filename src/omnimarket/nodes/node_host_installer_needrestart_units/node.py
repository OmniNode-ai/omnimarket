# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the needrestart unit installer."""

from .handlers.handler_needrestart_units import HandlerNeedrestartUnits


class NodeHostInstallerNeedrestartUnits(HandlerNeedrestartUnits):
    """Declarative entry point for the needrestart unit installer."""
