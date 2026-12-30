# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ports of node_branch_deploy_slot_effect: the pre-PR slot and the open pull request listing."""

from __future__ import annotations

from typing import Protocol


class SlotStepError(Exception):
    """One slot step failed; the message is the reason the result carries."""


class ProtocolOpenHeads(Protocol):
    """The open pull requests of one org repository, by number, with each head sha."""

    def open_heads(self, repo: str) -> tuple[dict[int, str], str | None]:
        """The open heads and None, or an empty mapping and the reason the listing could not be read."""
        ...


class ProtocolPreprSlot(Protocol):
    """One pre-PR slot's lifecycle. Every method raises :class:`SlotStepError` when its step fails."""

    def acquire(self, reason: str) -> int:
        """Claim a free slot and return its number."""
        ...

    def compose(self, slot: int, repo: str, head_sha: str, reason: str) -> None:
        """Compose ``head_sha`` of ``repo`` over the slot's runtime image and bring the slot up."""
        ...

    def read_ready(self, slot: int) -> bool:
        """Whether the slot's ``/ready`` answered ready."""
        ...

    def read_descriptor(self, slot: int) -> tuple[str, str]:
        """The slot descriptor's composed block: the commit and the image id ('' and '' when it composed nothing)."""
        ...

    def release(self, slot: int, reason: str) -> None:
        """Destroy the slot and give it back."""
        ...
