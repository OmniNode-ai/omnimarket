# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command, result, contract settings and store override of node_outbox_sender_ensure_effect."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelOutboxSender(_Frozen):
    """The sender of one outbox: the script (first candidate that exists) and its arguments.

    The sender runs on this interpreter when it can import ``requires_module`` (or none is named), else on the
    first ``python`` candidate that exists, else on this interpreter.
    """

    script: tuple[str, ...] = Field(min_length=1)
    args: tuple[str, ...] = ()
    requires_module: str | None = None
    python: tuple[str, ...] = ()


class ModelOutbox(_Frozen):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    directory: tuple[str, ...] = Field(min_length=1)
    age_limit_seconds: int = Field(ge=1)
    lock_file: str | None = None
    sender: ModelOutboxSender | None = None


class ModelOutboxLedger(_Frozen):
    lane: str = Field(min_length=1)
    ticket: str = Field(pattern=r"^OMN-\d+$")
    command_env: str = Field(min_length=1)
    timeout_seconds: int = Field(ge=1)
    retry_seconds: int = Field(ge=1)
    repeat_seconds: int = Field(ge=1)


class ModelOutboxSettingsStore(_Frozen):
    """The settings store row that may override the declared outboxes."""

    folder: str = Field(pattern=r"^/")
    name: str = Field(min_length=1)
    timeout_seconds: int = Field(ge=1)


class ModelOutboxSenderEnsureConfig(_Frozen):
    """The ``outbox_sender_ensure`` section of the node contract."""

    settings_store: ModelOutboxSettingsStore
    state_directory: tuple[str, ...] = Field(min_length=1)
    start_grace_seconds: int = Field(ge=0)
    ledger: ModelOutboxLedger
    outboxes: tuple[ModelOutbox, ...] = Field(min_length=1)


class ModelOutboxOverride(_Frozen):
    """The store's override of one declared outbox; an unset field keeps the contract's value."""

    directory: str | None = None
    age_limit_seconds: int | None = Field(default=None, ge=1)
    lock_file: str | None = None
    sender: ModelOutboxSender | None = None


class ModelOutboxSenderEnsureOverlay(_Frozen):
    outboxes: dict[str, ModelOutboxOverride] = Field(default_factory=dict)


class ModelOutboxSenderEnsureCommand(_Frozen):
    """One ensure pass over the declared outboxes."""


class ModelOutboxReport(_Frozen):
    name: str
    directory: str | None
    has_rows: bool = False
    rows: int = 0
    oldest_age_seconds: int | None = None
    sender: Literal[
        "not_declared", "not_needed", "running", "starting", "started", "unavailable"
    ] = "not_declared"
    alarm: Literal["not_due", "written", "already_written", "failed"] = "not_due"
    detail: str = ""


class ModelOutboxSenderEnsureResult(_Frozen):
    ok: bool
    outboxes: tuple[ModelOutboxReport, ...]
    warnings: tuple[str, ...] = ()
