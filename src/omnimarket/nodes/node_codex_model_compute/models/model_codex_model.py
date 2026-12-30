# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the Codex model choice (OMN-25552)."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelCodexModelRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    # The id a lane asks Codex to run; None (or blank) asks for the account default.
    codex_model: str | None = None
    # The lane's brief text, as the runner sends it: its metadata lines (``Security scope: yes``,
    # ``Round: <n>``) choose between the overlay's initial and escalation models when no id is asked.
    brief: str = ""
    # The lane's routing facts as typed fields (OMN-25633). An omitted fact is read from the brief;
    # a given one wins over the brief's text.
    security_scope: bool | None = Field(default=None, strict=True)
    round_count: int | None = Field(default=None, ge=1, strict=True)


class ModelCodexModelDeclaration(BaseModel):
    """The node's overlay: the declared Codex model ids."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    codex_models: tuple[Annotated[str, Field(pattern=r"^\S+$")], ...] = Field(
        min_length=1
    )
    # Selection by brief when a lane asks for no id; each must be one of ``codex_models``.
    initial_model: str | None = None
    escalation_model: str | None = None
    escalation_round_threshold: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _selected_ids_are_declared(self) -> ModelCodexModelDeclaration:
        for name in ("initial_model", "escalation_model"):
            value = getattr(self, name)
            if value is not None and value not in self.codex_models:
                raise ValueError(f"{name} {value!r} is not in codex_models")
        return self


class ModelCodexModelResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    # False only for an id the declaration does not list
    accepted: bool
    # The id to pass as ``-m``; None means pass no model flag (the account default)
    model: str | None = None
    reason: str
    declared: tuple[str, ...]
