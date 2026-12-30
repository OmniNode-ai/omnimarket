# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Move the old shell hook's unseen delegated exchanges (OMN-26620 AC102).

The same rules as omniclaude's installer (e77119c033). The shell hook ran with
the folder its onex-paths.sh chose when ONEX_STATE_DIR was unset:
``$OMNI_HOME/.onex_state``, else ``$XDG_STATE_HOME/omniclaude``, else
``~/.local/state/omniclaude``. ``onex delegation-hook`` reads ONEX_STATE_DIR,
else ``~/.onex_state``. Each session's exchanges go in front of any already
there, under the prompt handler's own locks; which copy of one run id stays and
what counts as damaged are the prompt handler's (OMN-28671), and the old file is
deleted only after the new one is written and read back.
"""

from __future__ import annotations

import fcntl
import logging
import os
from pathlib import Path

__all__ = ["move_old_prompt_history"]

_LOG = logging.getLogger(__name__)


def _move(source: Path, kept: Path) -> bool:
    """Move one session's file; False when there was nothing it could move."""
    from omnimarket.nodes.node_hook_delegate_effect.container import (
        build_prompt_handler,
    )

    kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (
        open(source.with_suffix(".lock"), "a") as old_lock,
        open(kept.with_suffix(".lock"), "a") as new_lock,
    ):
        fcntl.flock(old_lock, fcntl.LOCK_EX)
        fcntl.flock(new_lock, fcntl.LOCK_EX)
        return build_prompt_handler().move_history(source, kept)


def move_old_prompt_history() -> int:
    """Move what the old hook kept; returns how many session files moved.

    Never raises: a file that cannot be moved stays where it is, and the switch
    that asked goes on.
    """
    home = Path.home()
    new = Path(os.environ.get("ONEX_STATE_DIR") or home / ".onex_state")
    old = [home / ".local" / "state" / "omniclaude"]
    for name, tail in (("XDG_STATE_HOME", "omniclaude"), ("OMNI_HOME", ".onex_state")):
        value = os.environ.get(name, "")
        if Path(value).is_absolute():
            old.append(Path(value) / tail)
    target = new / "claude_prompt_history"
    moved = 0
    for state in old:
        store = state / "claude_prompt_history"
        try:
            if not store.is_dir() or store.resolve() == target.resolve():
                continue
            sources = sorted(store.glob("*.json"))
        except OSError as error:
            _LOG.warning("old delegation history not read: %s", error.strerror)
            continue
        for source in sources:
            try:
                moved += _move(source, target / source.name)
            except OSError as error:
                _LOG.warning("old delegation history not moved: %s", error.strerror)
    return moved
