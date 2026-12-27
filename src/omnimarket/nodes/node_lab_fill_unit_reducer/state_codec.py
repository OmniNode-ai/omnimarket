# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract-declared ``state_io`` codec of node_lab_fill_unit_reducer (OMN-28431).

The runtime loads the unit's row before ``handle``, then calls :meth:`StateIoCodec.flush`
for the row the handler staged and writes it under its own compare-and-set; a lost
race runs the handler again against the winning row.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

UnitState = Literal[
    "sent", "taken", "outcome_unknown", "not_taken", "finished", "failed", "refused"
]


class ModelLabFillUnitRow(BaseModel):
    """One stored unit. ``tenant_id``, ``state`` and ``in_flight`` are the runtime's columns."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    plan_unit_key: str
    tenant_id: str = ""
    lane: str = ""
    ticket: str = ""
    host: str = ""
    repo: str = ""
    revision: str = ""
    state: UnitState
    #: The digest of the request first assigned to this unit; ``""`` on an older row.
    request_digest: str = ""
    #: The time of the first tick that saw the row ``sent``, in epoch seconds; -1 before.
    waiting_since: int = -1
    in_flight: bool = False
    exit_code: int | None = None
    detail: str = ""


_STAGED: dict[str, str] = {}


def stage_row(row: ModelLabFillUnitRow) -> None:
    """Hold the row the handler decided until the runtime takes it."""
    _STAGED[row.plan_unit_key] = row.model_dump_json()


class StateIoCodec:
    """encode, decode and the post-handle flush bridge."""

    def encode(self, state: ModelLabFillUnitRow) -> bytes:
        return state.model_dump_json().encode("utf-8")

    def decode(self, raw: bytes | str) -> ModelLabFillUnitRow:
        return ModelLabFillUnitRow.model_validate_json(raw)

    def flush(self, cid: str) -> str | None:
        """The row the handler staged for ``cid`` this dispatch, or None."""
        return _STAGED.pop(cid, None)


__all__: list[str] = [
    "ModelLabFillUnitRow",
    "StateIoCodec",
    "UnitState",
    "stage_row",
]
