# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Native harness login verification owned by the delegation effect.

The placement probe supplies probe_bound and executes the rendered command on
its selected host. Keep the harness invocation and arguments at this boundary.
"""

from __future__ import annotations


def claude_login_probe_script(timeout_s: int) -> str:
    """Render the bounded native-login call, preserving output and exit status."""
    return (
        f'h=$(probe_bound {int(timeout_s)} claude --print "Reply with the single word ok" '
        "--model sonnet --output-format text 2>&1); hrc=$?"
    )
