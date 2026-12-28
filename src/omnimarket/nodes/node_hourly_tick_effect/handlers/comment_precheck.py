# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pre-model read of new Linear comments, through the ticketing node (OMN-28386)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelNewComments,
)

# A first line naming the agent that posted: actor: <lane> (<model>).
ACTOR_LINE = re.compile(r"actor:\s*[^\n()]+\([^\n()]+\)", re.IGNORECASE)


def read_new_comments(since: str, workspace_root: Path) -> ModelNewComments:
    """Count the comments after ``since``. A read that fails raises; it is never an empty window."""
    command = [
        sys.executable,
        "-m",
        "omnimarket.handlers.ticket.ticket_cli",
        "list-comments",
        "--since",
        since,
        "--lane",
        "hourly-tick",
        "--bus-lane",
        "dev",
        # The command refuses its bus without this, and the driver exports no default for it.
        "--omnibase-path",
        str(workspace_root),
    ]
    # The command bounds its own wait for the terminal; the host job bounds the fire.
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    lines = done.stdout.strip().splitlines()
    if done.returncode != 0 or not lines:
        raise RuntimeError(
            f"hourly-tick: the ticketing node did not list comments since {since} "
            f"(exit {done.returncode}); no model started. "
            f"{(lines[-1] if lines else done.stderr.strip())[-500:]}"
        )
    result = json.loads(lines[-1])["payload"]["result"]
    first_lines = [str(c["first_line"]).strip() for c in result["comments"]]
    return ModelNewComments(
        total=len(first_lines),
        unattributed=sum(not ACTOR_LINE.fullmatch(line) for line in first_lines),
        complete=result["comments_complete"],
    )
