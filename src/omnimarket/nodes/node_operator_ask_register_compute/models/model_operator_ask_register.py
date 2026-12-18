# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the operator ask register (OMN-27725)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

_TS = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"

StepKind = Literal[
    "operator", "collaborator", "cloud_owner", "ticketing_write", "lab_doable"
]
ActionKind = Literal[
    "ASK",
    "RE_ASK",
    "CLOSE",
    "DERIVED",
    "PARKED",
    "ROUTE_OTHER",
    "WORKER",
    "WAITING",
]


class ModelOperatorAskRow(BaseModel):
    """One person-held row of the active-work list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str = Field(min_length=1)
    kind: str = ""
    subject: str = Field(min_length=1)
    ticket: str = ""
    step: StepKind = Field(description="Whose step the row waits on.")
    owner: str = Field(
        default="", description="Named owner of a collaborator or cloud-owner step."
    )
    command: str = Field(
        min_length=1, description="The exact command or the exact message."
    )
    last_ask_id: str = Field(default="", description="The row's last ask id.")
    step_done: bool = Field(default=False, description="The step is already done.")

    @model_validator(mode="after")
    def _routed_rows_name_a_non_operator_owner(self) -> ModelOperatorAskRow:
        if self.step in (
            "collaborator",
            "cloud_owner",
        ) and self.owner.strip().lower() in (
            "",
            "operator",
        ):
            raise ValueError(
                f"row {self.row_id}: a {self.step} step names an owner other than the operator"
            )
        return self


class ModelOperatorLedgerRow(BaseModel):
    """One ledger row the caller read: an ask (MSG to=operator with question=), ACK, RULING or consent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ts: str = Field(pattern=_TS)
    type: Literal["MSG", "ACK", "RULING", "OPERATOR-CONSENT"]
    id: str = ""
    ticket: str = ""
    to: str = ""
    re: str = Field(default="", description="The ask id an ACK answers.")
    row_id: str = Field(default="", description="The active-work row an ask carries.")
    rows: list[str] = Field(
        default_factory=list,
        description="Row ids an answer (RULING or consent) names; each closes whatever its ticket.",
    )
    question: str = ""
    text: str = ""
    parks: bool = Field(
        default=False, description="A RULING that parks the row rather than answers it."
    )


class ModelOperatorAskRegisterRequest(BaseModel):
    """The person-held rows, the ledger rows read by the caller, and now."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: str = Field(
        pattern=_TS, description="ISO-Z time of the read (the caller's clock)."
    )
    rows: list[ModelOperatorAskRow]
    ledger: list[ModelOperatorLedgerRow] = Field(default_factory=list)
    reask_hours: int = Field(default=24, ge=1)


class ModelOperatorAskAction(BaseModel):
    """One action for one row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    action: ActionKind
    addressee: str = ""
    question: str = ""
    command: str = ""
    asked_at: str = ""
    due_at: str = ""
    age_seconds: int = 0
    cites: str = Field(
        default="", description="Timestamp of the ruling or answer cited."
    )
    ledger_cells: dict[str, str] = Field(
        default_factory=dict,
        description="On ASK and RE_ASK: the row_id, asked_at and due_at cells a writer appends.",
    )
    detail: str = ""


class ModelOperatorAskRegisterResult(BaseModel):
    """One action per row, in the request's row order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    actions: list[ModelOperatorAskAction] = Field(default_factory=list)
