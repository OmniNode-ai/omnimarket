# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the agent waker reads, keeps between passes and reports (OMN-28238).

The waker starts one agent turn for a message addressed to the agent and sends the answer back. Every name and
limit comes from the ``agent_wake`` block of the node contract, overridden by the file ``--settings`` names.
A message whose sender did not verify starts no turn, whatever ``accept_legacy`` says.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from importlib.resources import files
from typing import Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_agent_message_client_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["agent_wake_bounds"]
#: The most turns an hour any settings may declare.
MAX_TURNS_PER_HOUR: Final[int] = _BOUNDS["max_turns_per_hour_ceiling"]
#: Kinds that never start a turn, whatever the settings say: an answer must not start another round.
NEVER_WAKES: Final[frozenset[str]] = frozenset({"answer", "retract", "upvote"})


class ModelAgentWakeConfig(BaseModel):
    """The waker's settings; no field has a default here, the contract declares each one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_name: str
    thread: str
    allowed_senders: tuple[str, ...]
    reply_to: str
    reply_mention: str
    platform: str
    bus_lane: str
    wake_kinds: tuple[str, ...] = Field(min_length=1)
    max_turns_per_hour: int = Field(ge=1, le=MAX_TURNS_PER_HOUR)
    max_exchanges_per_thread: int = Field(ge=1)
    exchange_window_seconds: int = Field(ge=60)
    max_attempts_per_message: int = Field(ge=1)
    max_consecutive_failures: int = Field(ge=1)
    max_message_chars: int = Field(ge=1)
    max_reply_chars: int = Field(ge=1, le=8000)
    retry_delay_seconds: float = Field(gt=0)
    safety_pass_seconds: float = Field(gt=0)
    lookback_seconds: int = Field(ge=0)
    turn_address: str
    turn_timeout_seconds: float = Field(gt=0)
    prompt_preamble: str = Field(min_length=1)
    state_file: str

    @field_validator("wake_kinds")
    @classmethod
    def _an_answer_never_wakes(cls, kinds: tuple[str, ...]) -> tuple[str, ...]:
        refused = sorted(NEVER_WAKES.intersection(kinds))
        if refused:
            raise ValueError(f"these kinds never wake an agent: {', '.join(refused)}")
        return kinds


class EnumAgentWakeRefusal(StrEnum):
    SENDER_NOT_ALLOWED = "sender_not_allowed"
    UNVERIFIED_SENDER = "unverified_sender"
    NOT_A_WAKE_KIND = "not_a_wake_kind"
    TOO_LONG = "too_long"
    EXCHANGE_LIMIT = "exchange_limit"
    ATTEMPTS_SPENT = "attempts_spent"


class ModelAgentWakeRefusal(BaseModel):
    """One message the waker will never answer: its id, sender, thread and why, never its text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    message_id: str
    sender: str
    thread: str | None
    reason: EnumAgentWakeRefusal


class ModelAgentWakeFailure(BaseModel):
    """One turn or send that failed: the message id and the typed cause, never any text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    message_id: str
    cause: str


class ModelAgentWakeState(BaseModel):
    """What survives a restart: the read position, what is done, and the counts the limits are read from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    started_at: datetime | None = None
    since: datetime | None = None
    handled: dict[str, datetime] = {}
    attempts: dict[str, int] = {}
    turns_at: tuple[datetime, ...] = ()
    exchanges_at: tuple[datetime, ...] = ()
    consecutive_failures: int = 0
    stopped_reason: str = ""


class ModelAgentWakeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    config: ModelAgentWakeConfig
    state: ModelAgentWakeState


class ModelAgentWakeReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    answered: tuple[str, ...] = ()
    refused: tuple[ModelAgentWakeRefusal, ...] = ()
    failed: tuple[ModelAgentWakeFailure, ...] = ()
    #: The message ids of held answers that were given up, because a read no longer returned their message.
    dropped: tuple[str, ...] = ()
    held: int = 0
    #: True when the pass did, held or dropped something, so the log gets a line.
    eventful: bool = False
    #: True in one pass, the one that ended the waker; ``stopped`` waits until its alarm left or was given up.
    ended: bool = False
    stopped: bool = False
    alarm_sent: bool = False
    retry_after_seconds: float | None = None
    unverified: int = 0
    rejections: int = 0
    state: ModelAgentWakeState
