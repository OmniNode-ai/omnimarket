# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deployment overlay documents read by node_idle_slot_fill_effect.

The repository names, lab markers and experiment designs the idle-slot fill reads are
deployment facts: whoever runs the system supplies them in ``idle_slot_fill/overlay.yaml``
(and the ``repos`` overlay that resolves a role to a directory name). Nothing here carries
a value.
"""

from __future__ import annotations

from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelReposRoles(BaseModel):
    """The role fields of the shared ``repos`` overlay; its other fields belong to other readers."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    private_data: str | None = None
    plugin_source: str | None = None
    deploy: str | None = None
    knowledge_base: str | None = None


class ModelCloudBacklogOverlay(BaseModel):
    """What a free cloud slot may take from the backlog (``idle_slot_fill.cloud_backlog``)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    ruling: str | None = None
    note: str | None = None
    repos: list[str] = []
    excluded_repos: list[str] = []
    lab_markers: list[str] = []
    sprint_state_types: list[str] = []
    max_estimate: float | None = None
    window_hours: float = 24


class ModelBoardOverlay(BaseModel):
    """Where the fill reads the board's work list (OMN-23184) and how old it may be: the ``idle_slot_fill_board`` overlay.

    The floor's published document (``floor-simple.json``) holds one row per work class with every member and its owner state.
    ``classes`` names the classes whose unowned members the fill takes first; ``floor_relpath`` is under the registry root.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    floor_relpath: str
    max_age_s: int
    classes: list[str]


class ModelIdleSlotFillOverlay(BaseModel):
    """The ``idle_slot_fill`` overlay document; every field is optional so that an unset one refuses by name."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    process_fix_roles: list[str] | None = None
    mvp_repos: list[str] | None = None
    always_out_roles: list[str] | None = None
    # Kinds whose backlog items must name a repository (ModelBacklogItem); unset requires none.
    repo_required_kinds: list[str] | None = None
    cloud_backlog: ModelCloudBacklogOverlay | None = None
    experiment_designs: list[dict[str, Any]] | None = None


class ModelFillPriorityOverlay(BaseModel):
    """The ``fill_priority`` overlay (OMN-24520): the ticket send order and the holds. Every field is required."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    class_order: tuple[str, ...]
    rest_class: str = Field(min_length=1)
    # ticket id -> its class, one of class_order
    class_rows: dict[str, str]
    # A TERMINAL outcome matches an entry when it equals it or starts with "<entry>-".
    settled_outcomes: tuple[str, ...]
    settled_hold_hours: float = Field(gt=0, le=720)
    retry_outcomes: tuple[str, ...]
    retry_hold_hours: float = Field(gt=0, le=720)
    hold_labels: tuple[str, ...]

    @model_validator(mode="after")
    def _classes(self) -> Self:
        if len(set(self.class_order)) != len(self.class_order):
            raise ValueError("class_order names a class twice")
        if self.rest_class in self.class_order:
            raise ValueError("class_order holds rest_class")
        if not set(self.class_rows.values()) <= set(self.class_order):
            raise ValueError("class_rows names a class that class_order does not")
        return self
