# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What onex keeps and says about this computer's connection to the cloud (OMN-28703)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from omnibase_core.models.delegation.wire import ModelInferenceIntent
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_contract_section_layering import (
    lay_contract_section_under,
)


class EnumOwnComputerState(StrEnum):
    """Whether cloud tasks can come to this computer now."""

    NOT_CONNECTED = "not_connected"
    CONNECTING = "connecting"
    CONNECTED = "connected"


class EnumOwnComputerReason(StrEnum):
    """Why this computer is not connected. Each has one sentence in the node's contract."""

    DISCONNECTED = "disconnected"
    NOT_AGREED = "not_agreed"
    ALREADY_CONNECTED = "already_connected"
    NOT_OFFERED_HERE = "not_offered_here"
    SWITCHED_OFF = "switched_off"
    SIGN_IN_ENDED = "sign_in_ended"
    OTHER_ACCOUNT = "other_account"
    NO_ACCOUNT = "no_account"
    ACCOUNT_NOT_ACTIVE = "account_not_active"
    CLOUD_AWAY = "cloud_away"
    SERVER_AWAY = "server_away"
    SERVER_SILENT = "server_silent"
    SERVER_REFUSED_KEY = "server_refused_key"
    SERVER_WANTS_KEY = "server_wants_key"
    SERVER_NO_LIST = "server_no_list"
    NOT_SERVED = "not_served"
    SERVER_CHANGED = "server_changed"
    SETTINGS_UNREADABLE = "settings_unreadable"
    SIGN_IN_UNREADABLE = "sign_in_unreadable"
    DELIVERY_FILE_DAMAGED = "delivery_file_damaged"
    STOPPED_ABRUPTLY = "stopped_abruptly"


class ModelOwnServer(BaseModel):
    """One saved model server. Its address and key reference stay on this computer."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    kind: Literal["local", "openai_compatible"]
    name: str = Field(min_length=1)
    url: str = Field(min_length=1, repr=False)
    secret_ref: str | None = Field(default=None, repr=False)
    models: tuple[str, ...]


class ModelOwnComputerYes(BaseModel):
    """The one connection the person said yes to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: str
    account: str
    server: str
    server_fingerprint: str
    model: str


class ModelOwnComputerRecord(BaseModel):
    """The one state file under ~/.onex. It holds no address, no key and no host name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    computer_id: str = Field(pattern=r"^onex-[0-9a-f]{16}$")
    state: EnumOwnComputerState = EnumOwnComputerState.NOT_CONNECTED
    reason: EnumOwnComputerReason | None = None
    run_id: str | None = None
    environment: str | None = None
    server: str | None = None
    model: str | None = None
    changed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    #: Each session that announced a model and whose end the cloud did not confirm, and until when the
    #: cloud can count it. The cloud ends no earlier session when a new one is opened.
    sessions: dict[str, datetime] = Field(default_factory=dict)
    agreed: ModelOwnComputerYes | None = None
    #: A broken session stays open on purpose, for a running task, while onex tries again.
    left_open: bool = False
    #: onex waits to try again by itself. True only while a living onex holds the connection.
    #: Left out of the file when false, so that an onex without this field still reads it.
    retrying: bool = Field(default=False, exclude_if=lambda value: not value)


class ModelOwnComputerSettings(BaseModel):
    """The node contract's ``config`` block; a value given here wins over the contract's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool
    environments: tuple[str, ...]
    own_server_name: str
    lock_wait_seconds: float = Field(gt=0)
    threads_end_seconds: float = Field(gt=0)
    first_pull_records: int = Field(ge=1)
    exchange_path: str
    pull_path: str
    ingest_path: str
    exchange_timeout_seconds: float = Field(gt=0)
    token_margin_seconds: float = Field(gt=0)
    server_check_seconds: float = Field(gt=0)
    server_check_timeout_seconds: float = Field(gt=0, le=60)
    missed_lists: int = Field(ge=1)
    retry_seconds: float = Field(gt=0)
    retry_max_seconds: float = Field(gt=0)
    stop_check_seconds: float = Field(gt=0)
    detach_seconds: float = Field(gt=0)
    still_counted_seconds: float = Field(gt=0)
    still_counted: str
    question: str
    failed_answer: str
    task_notes: dict[str, str]
    reasons: dict[EnumOwnComputerReason, str]
    keeps_trying: str
    try_again: str
    try_again_after: tuple[EnumOwnComputerReason, ...]
    #: How each step is said in a terminal and in the onex TUI, which names no terminal command.
    steps: dict[Literal["terminal", "app"], dict[str, str]]

    @model_validator(mode="before")
    @classmethod
    def _from_the_contract(cls, given: object) -> object:
        return lay_contract_section_under(
            "node_own_computer_connect_effect", "config", given
        )


class ModelOwnComputerConnectRequest(BaseModel):
    """Connect this computer for one server and one model, after the person's yes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    onex_home: Path
    yes: ModelOwnComputerYes | None


class ModelOwnComputerConnectResult(BaseModel):
    """How the connection ended."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumOwnComputerReason
    was_connected: bool


class ModelOwnComputerChoice(BaseModel):
    """What would be connected, the question to ask first, and whether it was answered before."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    connection: ModelOwnComputerYes
    question: str
    already_agreed: bool


class ModelOwnComputerStateRequest(BaseModel):
    """Which onex home to read the state from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    onex_home: Path


class ModelOwnComputerCommand(BaseModel):
    """One of the three things a person can ask for in a terminal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: Literal["connect", "disconnect", "status"]
    onex_home: Path
    server: str | None = None
    model: str | None = None


class ModelOwnTask(BaseModel):
    """One cloud task for the person's own server, and the seconds the cloud still waits."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    intent: ModelInferenceIntent
    server: ModelOwnServer
    model: str
    seconds: float = Field(gt=0)
    failed_answer: str


__all__ = [
    "EnumOwnComputerReason",
    "EnumOwnComputerState",
    "ModelOwnComputerChoice",
    "ModelOwnComputerCommand",
    "ModelOwnComputerConnectRequest",
    "ModelOwnComputerConnectResult",
    "ModelOwnComputerRecord",
    "ModelOwnComputerSettings",
    "ModelOwnComputerStateRequest",
    "ModelOwnComputerYes",
    "ModelOwnServer",
    "ModelOwnTask",
]
