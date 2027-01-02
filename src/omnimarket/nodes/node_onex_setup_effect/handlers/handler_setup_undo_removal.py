# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Undo a removal in the onex TUI, in the cloud too (OMN-28737)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_feedback import RemovalUndo

if TYPE_CHECKING:
    from omnimarket.handlers.model_removal_undo import ModelRemovalSnapshot
    from omnimarket.models.cloud_provider_sync.model_cloud_part import ModelCloudPart

__all__ = ["HandlerSetupUndoRemoval", "with_cloud_lines"]


class HandlerSetupUndoRemoval:
    """Puts the setup back. The models that are back go to the cloud as after a command of
    ``onex models``: with the version they were compared with, and never over a change that
    was made there."""

    def handle(
        self,
        undo: RemovalUndo,
        snapshot: ModelRemovalSnapshot,
        follows: Callable[[str], Callable[[], ModelCloudPart]],
    ) -> tuple[str, ...] | None:
        """How the cloud part ended, or None when nothing was put back because the setup
        changed since. A provider that is back leaves the cloud alone: its removal did too.
        ``follows`` is called for each provider before, and what it gives back after; both
        end in a line, not in an error, when the cloud cannot be compared."""
        in_cloud = [follows(name) for name in snapshot.names]
        if not undo.put_back(snapshot):
            return None
        return tuple(line for after in in_cloud for line in after().lines)


def with_cloud_lines(outcome: Text, lines: Iterable[str]) -> Text:
    """``outcome``, and under it how the cloud part ended."""
    said = (Text(line.strip()) for line in lines if line.strip())
    return Text("\n").join((outcome, *said))
