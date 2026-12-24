# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the ticks a session creates at its start, read from the settings store (OMN-28222).

``concord_inbox_tick`` overrides the reader's own defaults of the Concord inbox check: ``enabled`` (on or off), ``cron``
(the schedule), ``skip_when_promptable`` (end a run without reading the inbox while Concord pushes the messages itself)
and ``routes`` (who a run passes an ask to). Every key is optional and no default lives here: a key the document does not
hold is the reader's default. A route is written into the tick's one-line prompt, so it holds no line break. The tick
takes its agent id on each run, so no agent or workspace id is a setting. Nothing here holds a secret.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictBool

SESSION_START_TICKS_OVERLAY_ID = "session_start_ticks"
_FIVE_CRON_FIELDS = r"^[0-9*/,-]+( [0-9*/,-]+){4}$"
_ONE_LINE = r"^[^\r\n]*[^\s][^\r\n]*$"


class ModelConcordRoute(BaseModel):
    """One topic of asks and the session a run passes them to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(pattern=_ONE_LINE, max_length=200)
    session: str = Field(pattern=_ONE_LINE, max_length=200)


class ModelConcordInboxTickSetting(BaseModel):
    """The overrides of the Concord inbox check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: StrictBool | None = None
    cron: str | None = Field(default=None, pattern=_FIVE_CRON_FIELDS, max_length=100)
    skip_when_promptable: StrictBool | None = None
    routes: tuple[ModelConcordRoute, ...] | None = None


class ModelSessionStartTicksOverlay(BaseModel):
    """The ``session_start_ticks`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    concord_inbox_tick: ModelConcordInboxTickSetting = ModelConcordInboxTickSetting()


__all__ = [
    "SESSION_START_TICKS_OVERLAY_ID",
    "ModelConcordInboxTickSetting",
    "ModelConcordRoute",
    "ModelSessionStartTicksOverlay",
]
