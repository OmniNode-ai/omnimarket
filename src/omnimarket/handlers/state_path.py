"""Resolve a relative ``.onex_state`` path under the declared state root."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from omnimarket.config.state_root import resolve_onex_state_root

STATE_DIR_NAME: Final[str] = ".onex_state"


def resolve_state_path(value: str | Path, *, purpose: str) -> Path:
    """Return ``value`` as a path a runtime can write: absolute unchanged, relative under the state root.

    A relative state path (``.onex_state/lab-alarm/state.json``) was written for a scheduled run whose working
    directory is the registry root; in a runtime container the working directory is a read-only root. The
    declared state root already *is* the ``.onex_state`` directory, so a leading ``.onex_state`` component is
    not repeated under it. Raises ``OnexStateRootUnconfiguredError`` for a relative value when no root is declared.
    """
    path = Path(value)
    if path.is_absolute():
        return path
    return resolve_state_path_under(resolve_onex_state_root(purpose=purpose), path)


def resolve_state_path_under(state_root: Path, value: str | Path) -> Path:
    """``value`` under an already-resolved ``state_root``: absolute unchanged, a leading ``.onex_state`` not repeated."""
    path = Path(value)
    if path.is_absolute():
        return path
    parts = path.parts
    if parts and parts[0] == STATE_DIR_NAME:
        parts = parts[1:]
    return state_root.joinpath(*parts)


__all__ = ["STATE_DIR_NAME", "resolve_state_path", "resolve_state_path_under"]
