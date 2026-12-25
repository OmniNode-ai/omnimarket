# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the operator ask writer (OMN-27725)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_operator_ask_register_compute.models.model_operator_ask_register import (
    ActionKind,
    ModelOperatorAskRow,
)
from omnimarket.nodes.node_operator_ask_register_effect.models.contract_config import (
    declared_config,
)

_TS = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"


class ModelOperatorAskWriteRequest(BaseModel):
    """Typed person-held rows plus the ledger rows as text; free text is never parsed for rows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: str = Field(
        pattern=_TS, description="ISO-Z time of the read (the caller's clock)."
    )
    rows: list[ModelOperatorAskRow]
    ledger_text: str = Field(
        default="",
        description="Ledger rows as text, one `ts | TYPE | key=value | ... | text` per line.",
    )
    parking_rulings: list[str] = Field(
        default_factory=list,
        description="Timestamps of RULING rows that park a row rather than answer it.",
    )
    reask_hours: int = Field(
        default_factory=lambda: int(declared_config()["reask_hours"]), ge=1
    )
    requested_by_lane: str = "operator-ask-register"
    append_timeout_s: float = Field(
        default_factory=lambda: float(declared_config()["append_timeout_s"]), gt=0
    )


class ModelOperatorAskWriteRow(BaseModel):
    """One row's action, its owner-cell text and the ask id and due time to write back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    action: ActionKind
    owner_cell: str = Field(min_length=1)
    ask_id: str = ""
    asked_at: str = ""
    due_at: str = ""
    appended: bool = False


class ModelOperatorAskWriteResult(BaseModel):
    """One entry per request row, in request order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ok", "error"] = "ok"
    message: str = ""
    rows: list[ModelOperatorAskWriteRow] = Field(default_factory=list)
