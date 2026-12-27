# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue hold list at the lab fill's two ways into the queue: ``queue-load`` and the open-change backfill (OMN-27720).

The list is the settings store record the contract's ``lane_queue.hold_list_overlay`` names. No record holds nothing; a
declared store that does not answer, or a bad record, raises, and the caller stores no line.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.models.queue_backfill import ModelQueueHoldList
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLineRefusal,
)


def read_hold_list(overlay_id: str, environ: Mapping[str, str]) -> ModelQueueHoldList:
    return load_store_setting(
        overlay_id, ModelQueueHoldList, environ, default=ModelQueueHoldList()
    )


def apply_hold_list(
    lines: Mapping[str, str], holds: ModelQueueHoldList
) -> tuple[dict[str, str], tuple[ModelLineRefusal, ...]]:
    """``(lines the list allows, refusals)``; a line's ticket is the second cell of its queue row."""
    kept: dict[str, str] = {}
    refused: list[ModelLineRefusal] = []
    for lane, raw in lines.items():
        ticket = raw.split("\t")[1].strip()
        if why := holds.refusal(ticket, lane):
            refused.append(
                ModelLineRefusal(
                    lane=lane, ticket=ticket, reason=f"{lane} refused: {why}"
                )
            )
        else:
            kept[lane] = raw
    return kept, tuple(refused)
