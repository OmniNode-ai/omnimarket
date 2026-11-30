# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The self-hosted stack files shipped in this package (OMN-26689).

`onex setup --path docker`, the /docker tab and `onex stack` all read them from
the installed package, never from the working folder, so a customer types no
file path.
"""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path


def shipped_stack_files() -> tuple[Path, Path]:
    """The shipped stack/compose.yaml and stack/topology.yaml, in that order."""
    stack = files("omnimarket.nodes.node_onex_setup_effect") / "stack"
    return Path(str(stack / "compose.yaml")), Path(str(stack / "topology.yaml"))


__all__ = ["shipped_stack_files"]
