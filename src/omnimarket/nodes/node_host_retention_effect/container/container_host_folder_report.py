# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The composition root of the folder read's report: it binds the list-only read to its protocol and nothing else.

It stands apart from the node's other root because the read itself resolves its settings from that one.
"""

from __future__ import annotations

from types import SimpleNamespace

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_folder_read import (
    HandlerHostFolderRead,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_folder_read import (
    FOLDER_READ_PROTOCOL,
)

HOST_FOLDER_REPORT_SERVICES = SimpleNamespace(
    get_service={FOLDER_READ_PROTOCOL: HandlerHostFolderRead()}.__getitem__
)
