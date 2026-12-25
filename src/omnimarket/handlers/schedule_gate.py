# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The schedule gate: when a scheduled job is due, and the run event it emits."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from importlib.resources import files
from typing import Literal

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
    ModelScheduleRunEvent,
)

REFUSED_DECLARATION_RETRY_SECONDS: float = yaml.safe_load(
    (files("omnimarket.handlers") / "contract.yaml").read_text(encoding="utf-8")
)["schedule_gate"]["refused_declaration_retry_seconds"]
"""How long a refused declaration stands before the gate reads the settings again.

A scheduled node is asked for its declaration on every runtime tick. A read builds a settings store, an event loop
and a connection, so a node whose declaration cannot be loaded must not pay that each tick (OMN-28167).
"""


class ScheduleGate:
    """Holds the last run of one scheduled job and decides when the next is due."""

    def __init__(
        self,
        node_name: str,
        *,
        declaration: ModelScheduleDeclaration | None = None,
        environ: Mapping[str, str] | None = None,
        model: type[ModelScheduleDeclaration] = ModelScheduleDeclaration,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._node_name = node_name
        self._declaration = declaration
        self._environ = environ
        self._model = model
        self._monotonic = monotonic
        self._refusal: NodeOverlayError | None = None
        self._refused_at = 0.0
        self._last_run: datetime | None = None

    def declaration(self) -> ModelScheduleDeclaration:
        """The job's declaration, read once. A refused read is raised again, unread, until the retry window ends."""
        if self._declaration is not None:
            return self._declaration
        if (
            self._refusal is not None
            and self._monotonic() - self._refused_at < REFUSED_DECLARATION_RETRY_SECONDS
        ):
            # A fresh traceback: raising the held error as it is would grow its frames on every tick.
            raise self._refusal.with_traceback(None)
        try:
            self._declaration = load_structured_overlay(
                self._node_name,
                self._model,
                self._environ,
            )
        except NodeOverlayError as exc:
            self._refusal = exc
            self._refused_at = self._monotonic()
            raise
        self._refusal = None
        return self._declaration

    def due(self, now: datetime) -> bool:
        interval = timedelta(seconds=self.declaration().run_interval_seconds)
        if self._last_run is None:
            return True
        return now - self._last_run >= interval

    def mark(self, now: datetime) -> None:
        self._last_run = now

    def rearm(self) -> None:
        """Forget the last run, so the next tick is due: a run that never sent must not hold off the retry."""
        self._last_run = None

    def run_event(
        self,
        *,
        tick_id: str,
        scheduled_for: datetime,
        fired_at: datetime,
        outcome: Literal["completed", "failed"],
        detail: str = "",
    ) -> ModelScheduleRunEvent:
        decl = self.declaration()
        return ModelScheduleRunEvent(
            job_id=decl.job_id,
            node_name=self._node_name,
            tick_id=tick_id,
            scheduled_for=scheduled_for,
            fired_at=fired_at,
            outcome=outcome,
            detail=detail,
        )
