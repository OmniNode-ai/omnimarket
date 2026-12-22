# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``standup_milestone`` overlay document through (OMN-27788).

The overlay already holds the milestone every standup leads with (its name, steps and blocking work, read from the overlay
file by node_standup_milestone_effect). RULING 2026-12-17T15:49:29Z added what the people decided is P0: ``p0_items``, the
ordered production steps, and ``fast_follow``, the work people said is not a blocker. OMN-28115 added ``p0_checks``: the read-only checks a P0 item's ``check_ids``
may name besides the milestone's own step checks, so a check for staging or production is a setting and never an edit to the overlay file. Every daily report leads with
``p0_items`` and names nothing else as a blocker. Both lists are settings: a set validates the whole document through this
model, so a malformed list is refused with nothing written. The milestone's own keys are kept as they are (``extra="allow"``).
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_ID = re.compile(r"[a-z][a-z0-9-]*")
_CHECK_FIELDS = {
    "http": ("url",),
    "workflow_run": ("repo", "workflow"),
    "board_probe": ("probe",),
}


class ModelStandupP0Item(BaseModel):
    """One production step the people decided is P0.

    ``keywords`` are the plain phrases a report uses for the step (a sentence that holds one names the step).
    ``check_ids`` name checks of the milestone's own steps whose reading is this item's live state; an item with none says in
    ``not_built`` why no check reads it yet, and its state is then ``not_built`` (never a guess).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str = Field(min_length=1)
    keywords: tuple[str, ...] = Field(min_length=1)
    when: str = ""
    check_ids: tuple[str, ...] = ()
    not_built: str = ""

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if _ID.fullmatch(value) is None:
            raise ValueError("an id is lowercase words joined by hyphens")
        return value

    @model_validator(mode="after")
    def _has_a_reading_or_a_reason(self) -> ModelStandupP0Item:
        if not self.check_ids and not self.not_built.strip():
            raise ValueError(
                "an item with no check_ids says in not_built why no check reads it"
            )
        return self


class ModelStandupP0Check(BaseModel):
    """One read-only check a P0 item names in ``check_ids``, declared beside the P0 list instead of in the milestone's steps (OMN-28115).

    The same shape as a step's check in the overlay file: ``id``, ``covers`` (what a pass proves, in plain words), ``plain_fail``
    and the kind's own fields (http: ``url``; workflow_run: ``repo`` and ``workflow``; board_probe: ``probe``). Optional fields
    (``branch``, ``event``, ``max_age_hours``, ``expect_status``, ``expect_json``, ``reason_paths``, ``timeout``) are kept as given.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    id: str
    kind: Literal["http", "workflow_run", "board_probe"]
    covers: str = Field(min_length=1)
    plain_fail: str = ""

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if _ID.fullmatch(value) is None:
            raise ValueError("an id is lowercase words joined by hyphens")
        return value

    @model_validator(mode="after")
    def _has_the_kinds_fields(self) -> ModelStandupP0Check:
        need = _CHECK_FIELDS[self.kind]
        extra = self.model_extra or {}
        missing = [k for k in need if not extra.get(k)]
        if missing:
            raise ValueError(f"a {self.kind} check needs {', '.join(missing)}")
        return self


class ModelStandupFastFollowItem(BaseModel):
    """Work the people said is not a blocker: a report names it only as not blocking."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str = Field(min_length=1)
    keywords: tuple[str, ...] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _slug(cls, value: str) -> str:
        if _ID.fullmatch(value) is None:
            raise ValueError("an id is lowercase words joined by hyphens")
        return value


class ModelStandupMilestoneOverlay(BaseModel):
    """The ``standup_milestone`` overlay document: the P0 list and the fast follows beside the milestone's own keys."""

    model_config = ConfigDict(frozen=True, extra="allow")

    p0_items: tuple[ModelStandupP0Item, ...] = ()
    p0_checks: tuple[ModelStandupP0Check, ...] = ()
    fast_follow: tuple[ModelStandupFastFollowItem, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _unique_ids(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for key in ("p0_items", "p0_checks", "fast_follow"):
                ids = [i.get("id") for i in data.get(key) or () if isinstance(i, dict)]
                if len(ids) != len(set(ids)):
                    raise ValueError(f"{key} ids must be unique")
        return data


__all__ = [
    "ModelStandupFastFollowItem",
    "ModelStandupMilestoneOverlay",
    "ModelStandupP0Check",
    "ModelStandupP0Item",
]
