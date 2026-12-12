# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which topic a work-ledger query goes to: the point lane or the window lane (OMN-26609).

One consumer served every query in order, so a point query (holds, open-claims, inbox) waited
behind window reads of up to 20000 rows. The contract declares a second command topic for the
point kinds; a caller picks its topic with ``command_topic_for``.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from omnimarket.models.work_ledger_query import EnumWorkLedgerQueryKind


class ModelWorkLedgerQueryLanes(BaseModel):
    """The two command topics and the kinds the point lane carries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_topic: str
    point_topic: str
    point_kinds: frozenset[EnumWorkLedgerQueryKind]


def load_query_lanes(contract_path: Path) -> ModelWorkLedgerQueryLanes:
    """Read the lanes from the node contract; a missing or empty declaration is an error."""
    with contract_path.open(encoding="utf-8") as handle:
        contract = yaml.safe_load(handle)
    dispatch = contract["runtime_dispatch"]
    kinds = (
        (contract.get("work_ledger_query") or {})
        .get("query_lanes", {})
        .get("point_kinds")
    )
    if not kinds:
        raise ValueError("work_ledger_query.query_lanes.point_kinds must be declared")
    lanes = ModelWorkLedgerQueryLanes(
        window_topic=str(dispatch["command_topic"]),
        point_topic=str(dispatch["point_command_topic"]),
        point_kinds=frozenset(EnumWorkLedgerQueryKind(k) for k in kinds),
    )
    if lanes.window_topic == lanes.point_topic:
        raise ValueError(
            "the point lane must be a different topic from the window lane"
        )
    return lanes


def command_topic_for(
    kind: EnumWorkLedgerQueryKind, lanes: ModelWorkLedgerQueryLanes
) -> str:
    """The command topic a query of this kind is sent to."""
    return lanes.point_topic if kind in lanes.point_kinds else lanes.window_topic
