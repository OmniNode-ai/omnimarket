# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for node_host_drift_plugin_folder_compute."""

from .handlers.handler_plugin_folder import HandlerHostDriftPluginFolder


class NodeHostDriftPluginFolderCompute(HandlerHostDriftPluginFolder):
    """Contract-defined judgement of declared plugins by their folder content."""
