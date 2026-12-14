# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a dashboard start is upgrading the local store (OMN-26620 AC36).

A file under the onex home holds the starting process's pid while it waits, so
the TUI page can say so whoever started it. Nothing heavy is imported: the TUI
reads this on its own event loop.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Present, holding the starter's pid, while a start upgrades the store.
UPDATING_MARKER = "dashboard.updating"


def dashboard_updating(onex_home: Path) -> bool:
    """Whether a start now running is upgrading the local store."""
    try:
        pid = int((onex_home / UPDATING_MARKER).read_text(encoding="utf-8").strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True
