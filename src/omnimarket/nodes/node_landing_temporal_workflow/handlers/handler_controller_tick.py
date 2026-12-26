# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass decision a controller tick answers with: the tick's own receipt status, or its exit code.

A tick that exited 0 answers the status its receipt carries (``OK``, ``DEGRADED``, ``UNKNOWN``). A tick that exited
otherwise answers ``tick_exit_<code>``: the step still succeeds, because a failed tick is the next scheduled pass's to
retry, never a second tick inside this pass. The detail names the tick number, its action counts and what it performed.
"""

from __future__ import annotations

import json

from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_controller_tick import (
    ModelLandingControllerTickReading,
)
from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_temporal import (
    ModelLandingPassDecision,
)


class HandlerLandingControllerTickAnswer:
    """Pure: a tick's exit code and receipt in, the pass's decision out."""

    def handle(
        self, reading: ModelLandingControllerTickReading
    ) -> ModelLandingPassDecision:
        receipt: dict[str, object] = {}
        if reading.receipt_json:
            loaded = json.loads(reading.receipt_json)
            receipt = dict(loaded) if isinstance(loaded, dict) else {}
        parts = [f"exit={reading.exit_code}"]
        if receipt:
            parts.insert(0, f"tick={receipt.get('tick')}")
            actions = receipt.get("actions")
            if isinstance(actions, dict):
                parts.extend(
                    f"{kind}={count}" for kind, count in sorted(actions.items())
                )
            performed = receipt.get("performed")
            if isinstance(performed, list):
                parts.append(f"performed={len(performed)}")
            if receipt.get("refusal"):
                parts.append(f"refusal={receipt['refusal']}")
        else:
            parts.append("no new receipt")
        if reading.before_failed:
            parts.append(f"before_failed={reading.before_failed}")
        status = str(receipt.get("status") or "") if reading.exit_code == 0 else ""
        tick = receipt.get("tick")
        return ModelLandingPassDecision(
            tick=tick if isinstance(tick, int) else None,
            status=status or f"tick_exit_{reading.exit_code}",
            detail=" ".join(parts),
            decided_at=str(receipt.get("ts") or ""),
        )
