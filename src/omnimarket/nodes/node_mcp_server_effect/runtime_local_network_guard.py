# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Launch local MCP processes with inherited, local-only network access."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import NoReturn

# Seatbelt applies to the replaced process and all its descendants. Only the
# explicitly named private control socket is permitted for outbound connects.
MACOS_LOCAL_PROFILE = (
    "(version 1)(allow default)(deny network-outbound)"
    "(allow network-outbound (remote unix-socket "
    '(path-literal (param "APR_SOCKET"))))'
)


def exec_guarded(argv: list[str], *, unix_socket: Path) -> NoReturn:
    """Replace the launcher with a guarded server. Fail closed if unavailable."""
    if sys.platform != "darwin":
        raise SystemExit("Local-only MCP guard is not available on this platform")
    if not argv or not unix_socket.is_absolute():
        raise ValueError("A command and an absolute control socket path are required")
    canonical_socket = unix_socket.parent.resolve() / unix_socket.name
    args = [
        "/usr/bin/sandbox-exec",
        "-D",
        f"APR_SOCKET={canonical_socket}",
        "-p",
        MACOS_LOCAL_PROFILE,
        *argv,
    ]
    try:
        os.execv(args[0], args)
    except OSError as error:
        raise SystemExit(f"Local-only MCP guard could not start: {error}") from None
