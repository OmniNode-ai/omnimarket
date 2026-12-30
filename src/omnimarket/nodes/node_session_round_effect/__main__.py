# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Launchd entry point for the session-round effect."""

from .runtime_session_round import main

if __name__ == "__main__":
    raise SystemExit(main())
