# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolFileSecretHide`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_file_secret_hide_compute.handlers.handler_file_secret_hide_compute import (
    HandlerFileSecretHideCompute,
)
from omnimarket.nodes.node_file_secret_hide_compute.protocols.protocol_file_secret_hide import (
    ProtocolFileSecretHide,
)

FILE_SECRET_HIDE: Final[ProtocolFileSecretHide] = HandlerFileSecretHideCompute()
