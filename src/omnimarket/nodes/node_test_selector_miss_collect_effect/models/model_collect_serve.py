# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve tick's typed pass: the routes it reads and the evidence one pass leaves."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_attribution_record import (
    ModelRecordCheckRun,
)


class ModelServeRoute(BaseModel):
    """One served operation: its command topic and the topic its answer is published on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: str
    command_topic: str
    terminal_topic: str


class ModelServePassRequest(BaseModel):
    """The routes of one pass, read in order, with the pass's bus reads and writes and what answers each operation."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    routes: tuple[ModelServeRoute, ...]
    #: ``read(topic) -> list[str]`` of the command reader.
    read: Callable[[str], list[str]]
    #: ``publish(topic, body, key)`` of the answer publisher.
    publish: Callable[[str, bytes, str | None], None]
    #: Answers a collect command.
    collect: Callable[[Any], BaseModel]
    #: Answers a record publication command; None leaves that route unread.
    record: Callable[[Any], BaseModel] | None


class ModelRecordWriteRoute(BaseModel):
    """How one check_run_create reaches the write node: the lane's bus, the caller on it and the answer's bound."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    #: Returns the async context manager of the declared lane's bus.
    open_bus: Callable[[], Any]
    #: Builds the node caller over an open bus.
    caller: Callable[[Any], Any]
    timeout_s: float


class ModelEnsureCheckRun(BaseModel):
    """One check run to hold on a repository's commit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    check_run: ModelRecordCheckRun


class ModelCollectServeEvidence(BaseModel):
    """What one pass did, written to the unit heartbeat."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    records: int
    answered: int
    unreadable: int
    failed: int
    exit_code: int
    statuses: tuple[str, ...] = ()
    correlation_ids: tuple[str, ...] = ()


class ModelRecordKept(BaseModel):
    """Whether this call created the night's row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    created: bool


class ModelCheckRunHeld(BaseModel):
    """Whether the check run was written by this call or was already there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Literal["created", "exists"]
