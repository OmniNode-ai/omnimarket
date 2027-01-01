# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and reading of a code artifact's presence."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator


class ModelCodeLanguageEntry(BaseModel):
    """One unparsed language's fence tags and declaration patterns."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    tags: tuple[str, ...]
    text_and_comments: str
    #: Whether a block comment may hold another one.
    nested_comments: bool
    declarations: tuple[str, ...]

    @field_validator("tags", "declarations")
    @classmethod
    def _not_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Require a non-empty sequence."""
        if not value:
            raise ValueError("sequence must not be empty")
        return value


class ModelCodeLanguages(BaseModel):
    """The list of unparsed languages, with no tag shared by two entries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    languages: tuple[ModelCodeLanguageEntry, ...]

    @field_validator("languages")
    @classmethod
    def _languages_not_empty(
        cls, value: tuple[ModelCodeLanguageEntry, ...]
    ) -> tuple[ModelCodeLanguageEntry, ...]:
        """Require at least one language entry."""
        if not value:
            raise ValueError("languages must not be empty")
        return value

    @model_validator(mode="after")
    def _tags_unique(self) -> ModelCodeLanguages:
        """Require every fence tag to belong to at most one entry."""
        seen: set[str] = set()
        for entry in self.languages:
            for tag in entry.tags:
                if tag in seen:
                    raise ValueError(f"duplicate fence tag: {tag}")
                seen.add(tag)
        return self


class ModelCodeArtifactPresenceRequest(BaseModel):
    """The answer and prompt whose code artifact is checked, and the languages to know."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    content: str
    task_prompt: str | None = None
    #: The languages the gate has no parser for.
    languages: ModelCodeLanguages


class ModelCodeArtifactPresence(BaseModel):
    """Whether a code artifact is present or absent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    presence: Literal["present", "absent"]
    language: str | None = None

    @model_validator(mode="after")
    def _language_only_when_present(self) -> ModelCodeArtifactPresence:
        """Require language to be unset unless presence is present."""
        if self.presence != "present" and self.language is not None:
            raise ValueError("language may be set only when presence is present")
        return self
