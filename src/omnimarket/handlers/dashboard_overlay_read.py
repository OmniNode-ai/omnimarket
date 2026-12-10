# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the dashboard overlay and resolve its bind (moved out of the local command)."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.handlers.cli_failure import fail
from omnimarket.nodes.node_local_dashboard_serve_effect.models import (
    DashboardBindError,
    resolve_dashboard_bind,
)


def dashboard_bind(overlay_path: Path | None) -> tuple[str, int]:
    """The host and port the overlay names; a command stops in one sentence if it cannot be read."""
    loaded = None
    if overlay_path is not None:
        try:
            loaded = yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError, UnicodeError) as exc:
            fail(
                "dashboard_overlay_unreadable",
                command="onex dashboard",
                detail=repr(exc),
            )
    overlay = loaded if isinstance(loaded, dict) else {}
    try:
        return resolve_dashboard_bind(overlay)
    except DashboardBindError as exc:
        fail(exc.word, command="onex dashboard", detail=exc.detail, **exc.values)


__all__ = ["dashboard_bind"]
