# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for registry configuration that belongs to no single node (OMN-22478).

Each is what the overlay home validates a document through before holding it, and imports pydantic
alone, because that check installs pydantic and pyyaml and nothing else. No value lives here: the
documents are private deployment data and stay in the overlay home.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelRegistryRepositoryLanding(BaseModel):
    """How a repository lands: one pull request at a time, against this required check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strict_base: bool
    required_context: str = Field(min_length=1)


class ModelRegistryRepository(BaseModel):
    """One repository a registry root clones."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    type: str = Field(min_length=1)
    description: str = Field(min_length=1)
    landing: ModelRegistryRepositoryLanding | None = None
    owner: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.@/-]*$")


class ModelRepositoryRegistryOverlay(BaseModel):
    """The registry root's clone list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repositories: tuple[ModelRegistryRepository, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _names_are_unique(self) -> Self:
        names = [entry.name for entry in self.repositories]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(f"repository names repeat: {repeated}")
        return self


class ModelLaneRulesOverlay(BaseModel):
    """The standing rules block every lane brief embeds, as one document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1]
    rules_block: str = Field(min_length=1)


class ModelPillarOwner(BaseModel):
    """Who a pillar's new tickets are assigned to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    owner_linear_user_id: str = Field(min_length=1)
    owner_github_login: str | None = None
    assignable_by_lanes: bool = True


class ModelPillarOwnersOverlay(BaseModel):
    """Ticket assignment by pillar."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pillars: dict[str, ModelPillarOwner] = Field(min_length=1)


def _is_stamp(value: object) -> bool:
    """A date or time as YAML reads it, or the ISO text of one, the form a JSON document holds it in."""
    if isinstance(value, str):
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
        return True
    return isinstance(value, (date, datetime))


class ModelVocabularyOverlay(BaseModel):
    """A vocabulary: named lists of strings, with resolved-at stamps and a cache age beside them.

    The list names differ per vocabulary and belong to their readers, so the key set is open, but
    every value is still checked: a list of strings, or a stamp (``*_at``: a date, or its ISO text, which is
    what the settings store holds, OMN-26636) or a day count (``*_days``). A key of any other kind refuses rather than passing unread. At least one list.
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    schema_version: Literal[1]

    @model_validator(mode="after")
    def _values_are_closed(self) -> Self:
        extras = self.model_extra or {}
        lists = 0
        for key, value in extras.items():
            if key.endswith("_at") and _is_stamp(value):
                continue
            if (
                key.endswith("_days")
                and isinstance(value, int)
                and not isinstance(value, bool)
            ):
                continue
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                lists += 1
                continue
            raise ValueError(
                f"vocabulary key {key} is neither a list of strings nor a stamp"
            )
        if lists == 0:
            raise ValueError("a vocabulary holds at least one list")
        return self


# OMN-21261: one line of a declared_settings register list, "<scope> <NAME>=<value>". The undeclared-read check counts a
# line as a declaration only when it matches this, and takes the pattern from here, so the settings store's set can
# refuse a line the check would skip.
DECLARED_ENTRY = re.compile(r"^\S+ ([A-Za-z_][A-Za-z0-9_]*)=")


class ModelDeclaredSettingsOverlay(ModelVocabularyOverlay):
    """The declared_settings register: a vocabulary whose set-able lists hold lines the undeclared-read check can read.

    A line in ``declared_repo_variables`` or ``declared_build_args`` that does not match ``DECLARED_ENTRY`` declares
    nothing, so a set that stored it would look good and change nothing. The loader keeps its own pinned model; only the
    settings store's set uses this one.
    """

    @model_validator(mode="after")
    def _declared_lines_are_readable(self) -> Self:
        for key in ("declared_repo_variables", "declared_build_args"):
            lines = (self.model_extra or {}).get(key) or []
            unreadable = [
                line
                for line in lines
                if not (isinstance(line, str) and DECLARED_ENTRY.match(line))
            ]
            if unreadable:
                raise ValueError(
                    f"{key} lines the undeclared-read check cannot read: {unreadable}"
                )
        return self


class ModelScalarValueOverlay(BaseModel):
    """A document that declares one string value, read by a repository-variable entry (``format: scalar``, ``select: value``).

    A role ARN or a name is the kind of value it holds. The string is non-empty, carries no surrounding
    whitespace or newline (a variable value is used as it is), and the document holds no other key.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1]
    value: str = Field(min_length=1)

    @model_validator(mode="after")
    def _value_is_trimmed(self) -> Self:
        if self.value != self.value.strip() or "\n" in self.value:
            raise ValueError(
                "a scalar value carries no surrounding whitespace or newline"
            )
        return self


__all__ = [
    "DECLARED_ENTRY",
    "ModelDeclaredSettingsOverlay",
    "ModelLaneRulesOverlay",
    "ModelPillarOwner",
    "ModelPillarOwnersOverlay",
    "ModelRegistryRepository",
    "ModelRegistryRepositoryLanding",
    "ModelRepositoryRegistryOverlay",
    "ModelScalarValueOverlay",
    "ModelVocabularyOverlay",
]
