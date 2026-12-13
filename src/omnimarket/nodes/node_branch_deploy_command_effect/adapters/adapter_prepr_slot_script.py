# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pre-PR slot port over the host's own slot script (OMN-26637).

Cuts a worktree of the infra clone and one of the omnimarket clone at the pull request head, runs
``prepr_verify_lane.sh --composed-omnimarket`` on the first free slot of the overlay's list, and returns the slot
descriptor the script prints. The infra target and the siblings stage from dev-merge tags inside the script, and the
omnimarket head is layered over the slot's runtime image; no dev tag is minted and nothing reaches the dev lane.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

from omnimarket.nodes.node_branch_deploy_command_effect.models.model_prepr_slot_reading import (
    ModelPreprSlotReading,
)
from omnimarket.nodes.node_branch_deploy_command_effect.overlay import (
    ModelPreprSlotOverlay,
)

# prepr_verify_lane.sh EXIT_SLOT_LOCK_CONTENDED: the slot is held, so the next slot in the list is tried.
EXIT_SLOT_LOCK_CONTENDED = 8


class AdapterPreprSlotScript:
    """Implements ProtocolPreprSlot by running the slot script the overlay names."""

    def __init__(self, overlay: ModelPreprSlotOverlay) -> None:
        self._overlay = overlay

    async def _run(self, *argv: str) -> tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(
                process.communicate(), timeout=self._overlay.timeout_seconds
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            return 124, "", f"timed out after {self._overlay.timeout_seconds}s"
        return process.returncode or 0, out.decode(), err.decode()

    async def bring_up(
        self, *, pr_number: int, head: str, reason: str
    ) -> ModelPreprSlotReading:
        overlay = self._overlay
        root = Path(overlay.worktree_root) / f"pr-{pr_number}-{head[:12]}"
        infra, market = root / "infra", root / "omnimarket"
        try:
            for clone, tree, ref in (
                (overlay.infra_clone, infra, overlay.infra_ref),
                (overlay.omnimarket_clone, market, head),
            ):
                code, _, err = await self._run(
                    "git", "-C", clone, "worktree", "add", "--detach", str(tree), ref
                )
                if code != 0:
                    return ModelPreprSlotReading(
                        status="refused",
                        detail=f"worktree of {Path(clone).name} at {ref[:12]} failed: {err.strip()[-300:]}",
                    )
            last = "no slot in the overlay list"
            for slot in overlay.slots:
                code, out, err = await self._run(
                    overlay.script,
                    "--slot",
                    str(slot),
                    "--worktree",
                    str(infra),
                    "--composed-omnimarket",
                    str(market),
                    "--reason",
                    reason,
                )
                if code == EXIT_SLOT_LOCK_CONTENDED:
                    last = f"slot {slot} is held"
                    continue
                if code != 0:
                    return ModelPreprSlotReading(
                        status="refused",
                        detail=f"slot {slot} bring-up exited {code}: {err.strip()[-300:]}",
                    )
                try:
                    json.loads(out)
                except ValueError:
                    return ModelPreprSlotReading(
                        status="refused",
                        detail=f"slot {slot} came up but printed no descriptor JSON",
                    )
                return ModelPreprSlotReading(status="read", slot_descriptor=out.strip())
            return ModelPreprSlotReading(status="refused", detail=last)
        finally:
            for clone, tree in (
                (overlay.infra_clone, infra),
                (overlay.omnimarket_clone, market),
            ):
                if tree.exists():
                    await self._run(
                        "git", "-C", clone, "worktree", "remove", "--force", str(tree)
                    )
            shutil.rmtree(root, ignore_errors=True)
