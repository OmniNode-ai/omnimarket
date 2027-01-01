# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the one-copy check: the overlay, one referrer, the two requests and the result (OMN-24558)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ReferrerKind = Literal["unit", "tick", "source"]


#: Non-empty text with no edge whitespace.
Marker = Annotated[str, StringConstraints(pattern=r"^\S(.*\S)?$")]


class ModelImplementation(BaseModel):
    """One implementation of a behaviour; it is live when a marker is a substring of an installed unit's or a tick's text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    markers: tuple[Marker, ...] = Field(min_length=1)


class ModelBehaviour(BaseModel):
    """A behaviour that must exist once; ``fix_landed_in`` names the implementation the latest fix landed in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    implementations: tuple[ModelImplementation, ...] = Field(min_length=1)
    fix_landed_in: str | None = None

    @model_validator(mode="after")
    def _ids_are_unique_and_the_fix_is_one_of_them(self) -> ModelBehaviour:
        ids = [implementation.id for implementation in self.implementations]
        if len(set(ids)) != len(ids):
            raise ValueError(
                f"behaviour {self.name}: implementation ids are not unique"
            )
        if self.fix_landed_in is not None and self.fix_landed_in not in ids:
            raise ValueError(
                f"behaviour {self.name}: fix_landed_in {self.fix_landed_in!r} is not an implementation id"
            )
        return self


class ModelResource(BaseModel):
    """A resource with several possible writers: a source that holds a write marker must hold a lock marker."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    write_markers: tuple[Marker, ...] = Field(min_length=1)
    lock_markers: tuple[Marker, ...] = Field(min_length=1)


class ModelReferrerSource(BaseModel):
    """One thing the file reader reads under the registry root; ``yaml_key`` picks a subtree of a YAML file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    kind: ReferrerKind
    path: str = Field(min_length=1)
    yaml_key: str | None = None
    #: A line of this source that starts with one of these is a comment: it neither runs, writes nor locks anything.
    comment_prefixes: tuple[Marker, ...] = ()


class ModelOneCopyCheckSettings(BaseModel):
    """What the effect checks, supplied by the caller; the package ships no behaviour, marker, resource or path."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    emission_piece: int = Field(ge=1, le=18)
    behaviours: tuple[ModelBehaviour, ...]
    resources: tuple[ModelResource, ...]
    referrer_sources: tuple[ModelReferrerSource, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _something_is_checked(self) -> ModelOneCopyCheckSettings:
        if not self.behaviours and not self.resources:
            raise ValueError("the settings name no behaviour and no resource to check")
        return self


class ModelReferrer(BaseModel):
    """An installed unit's declaration, a tick's source or a writer's source, as text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    kind: ReferrerKind
    text: str
    comment_prefixes: tuple[Marker, ...] = ()


class ModelOneCopyCheckRequest(BaseModel):
    """The input of the pure check: what must exist once, what is locked, and the referrers already read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    as_of: datetime
    behaviours: tuple[ModelBehaviour, ...]
    resources: tuple[ModelResource, ...]
    referrers: tuple[ModelReferrer, ...] = Field(min_length=1)


class ModelOneCopyCheckRunRequest(BaseModel):
    """The input of the effect: the settings, and the registry root their source paths are under.

    ``as_of`` is the instant the result is stamped with; unset means the clock's reading.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_root: str = Field(min_length=1)
    settings: ModelOneCopyCheckSettings
    as_of: datetime | None = None


class ModelLiveImplementation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    referrers: tuple[str, ...]


class ModelOneCopyFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    subject: str
    detail: str


class ModelBehaviourReading(BaseModel):
    """What one behaviour reads: the live implementations with the referrers that run them, and the copies nothing runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    live: tuple[ModelLiveImplementation, ...]
    unreferenced: tuple[str, ...]
    fix_landed_in: str | None


class ModelResourceReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    writers: tuple[str, ...]
    writers_without_lock: tuple[str, ...]


class ModelOneCopyCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    as_of: datetime
    ok: bool
    behaviours: tuple[ModelBehaviourReading, ...]
    resources: tuple[ModelResourceReading, ...]
    findings: tuple[ModelOneCopyFinding, ...]
