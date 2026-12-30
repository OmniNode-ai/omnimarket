# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Linear snapshot file ``linear-<UTC date>.json``: the shape its writer and every reader share.

One typed shape serves every reader of the file: the lab fill generator (``id``, ``title``,
``description``, ``statusType``, ``assignee``, ``labels``, ``project``, ``projectId``, ``parentId`` per issue and the
top-level ``operator``), plans-today's identity sidecar (``operator`` is the resolved Linear user id of the
signed-in subject, never the literal ``me``, and every issue names its ``assignee``), plans-today's
snapshot loader (``status``, ``statusType``, ``updatedAt``, ``priority``) and the sprint closer's ticket list. The
snapshot holds the signed-in subject's open issues, so every issue's ``assignee`` is the ``operator``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TicketId = Annotated[str, StringConstraints(pattern=r"^OMN-\d+$")]

# The sidecar beside the snapshot files, in the same directory.
STATE_FILE = "linear-snapshot-state.json"


class ModelSnapshotAttachment(BaseModel):
    """One attachment of an issue (a pull request link, for the merged-implementation rule), as Linear returns it."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    source_type: str = Field(default="", alias="sourceType")
    title: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class ModelSnapshotIssue(BaseModel):
    """One issue of the snapshot, as the JSON file spells it (``statusType`` and ``updatedAt`` are camel case)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    id: TicketId
    title: str
    status: str
    status_type: str = Field(alias="statusType")
    assignee: NonEmpty
    labels: tuple[str, ...] = ()
    project: str = ""
    # The project's id, so a reader can match a project by id as well as by name; empty for an issue in no project and
    # in a file written before the key existed.
    project_id: str = Field(default="", alias="projectId")
    # The identifier of the issue's parent (``OMN-22867``), null for an issue with none and in a file written before the
    # key existed. The work list reads scope up this chain.
    parent_id: str | None = Field(default=None, alias="parentId")
    updated_at: NonEmpty = Field(alias="updatedAt")
    description: str = ""
    priority: str | None = None
    #: The issue's attachments and its child ids, as the read saw them. ``None`` means the part was not read (a file
    #: written before the node held it, or a page with more than the read asked for), never "has none": a reader that
    #: needs the part reads Linear for it. ``()`` means read and empty.
    attachments: tuple[ModelSnapshotAttachment, ...] | None = None
    children: tuple[str, ...] | None = None


class ModelSnapshotAncestor(BaseModel):
    """One ancestor of an issue that is not itself in ``issues`` (unassigned to the operator, or closed): the parent and
    project the work list's scope walk reads. It is not an open issue and never a work item."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    id: NonEmpty
    parent_id: str | None = Field(default=None, alias="parentId")
    project: str = ""
    project_id: str = Field(default="", alias="projectId")


class ModelLinearSnapshot(BaseModel):
    """The file: who it was read as, that subject's open issues and the ancestors those issues name."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    operator: NonEmpty
    issues: tuple[ModelSnapshotIssue, ...]
    # Every ancestor of an issue that is not itself an issue, once; absent in a file written before the key existed.
    ancestors: tuple[ModelSnapshotAncestor, ...] = ()

    @model_validator(mode="after")
    def _read_as_a_resolved_subject(self) -> ModelLinearSnapshot:
        if self.operator.lower() == "me":
            raise ValueError(
                "operator is the literal 'me', not the resolved Linear user id of the signed-in subject"
            )
        foreign = sorted(i.id for i in self.issues if i.assignee != self.operator)
        if foreign:
            raise ValueError(
                f"issues not assigned to the operator: {', '.join(foreign)}"
            )
        return self


__all__ = [
    "ModelLinearSnapshot",
    "ModelSnapshotAncestor",
    "ModelSnapshotAttachment",
    "ModelSnapshotIssue",
    "NonEmpty",
    "TicketId",
]


class ModelLinearSnapshotState(BaseModel):
    """The sidecar beside the snapshot: when it was last read well, and what the last attempt did."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    schema_id: Literal["omni.linear-snapshot-state/1"] = Field(
        default="omni.linear-snapshot-state/1", alias="schema"
    )
    last_good_read_at: NonEmpty
    last_full_read_at: NonEmpty
    last_attempt_at: NonEmpty
    last_attempt_status: Literal["written", "partial", "stale", "failed"]
    last_attempt_reason: str = ""
    age_s: int = Field(default=0, ge=0, strict=True)

    @model_validator(mode="after")
    def check_dates(self) -> ModelLinearSnapshotState:
        for value in (
            self.last_full_read_at,
            self.last_good_read_at,
            self.last_attempt_at,
        ):
            if datetime.fromisoformat(value).tzinfo is None:
                raise ValueError("Snapshot observations must include a timezone")
        return self
