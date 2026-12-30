# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory adapters of the slot effect's ports, for tests."""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_branch_deploy_slot_effect.protocols.protocol_prepr_slot import (
    SlotStepError,
)


class InMemoryOpenHeads:
    """Answers a fixed listing of open heads by repository, or a fixed error."""

    def __init__(
        self, heads: dict[str, dict[int, str]], error: str | None = None
    ) -> None:
        self._heads = heads
        self._error = error

    def open_heads(self, repo: str) -> tuple[dict[int, str], str | None]:
        if self._error is not None:
            return {}, self._error
        return dict(self._heads.get(repo, {})), None


class InMemoryPreprSlot:
    """Records every call; ``fail_at`` names the step that raises."""

    def __init__(
        self,
        slot: int,
        ready: bool,
        composed_commit: str,
        composed_image_id: str = "sha256:" + "0" * 64,
        fail_at: str | None = None,
    ) -> None:
        self._slot = slot
        self._ready = ready
        self._commit = composed_commit
        self._image = composed_image_id
        self._fail_at = fail_at
        self.calls: list[tuple[Any, ...]] = []

    def _step(self, name: str, *args: Any) -> None:
        self.calls.append((name, *args))
        if self._fail_at == name:
            raise SlotStepError(f"{name} failed")

    def acquire(self, reason: str) -> int:
        self._step("acquire")
        return self._slot

    def compose(self, slot: int, repo: str, head_sha: str, reason: str) -> None:
        self._step("compose", slot, repo, head_sha)

    def read_ready(self, slot: int) -> bool:
        self._step("read_ready", slot)
        return self._ready

    def read_descriptor(self, slot: int) -> tuple[str, str]:
        self._step("read_descriptor", slot)
        return self._commit, self._image

    def release(self, slot: int, reason: str) -> None:
        self._step("release", slot)
