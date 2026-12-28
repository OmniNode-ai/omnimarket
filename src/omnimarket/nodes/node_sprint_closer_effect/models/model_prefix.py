# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings in front of one test command, and how two of them compare (OMN-28224)."""

from __future__ import annotations

import json
from enum import StrEnum

from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)


class EnumComparison(StrEnum):
    """Whether the settings of a run are the settings its criterion asked for."""

    ASKED_NOT_UNDERSTOOD = "asked_not_understood"
    RAN_NOT_UNDERSTOOD = "ran_not_understood"
    SETTING_MISSING = "setting_missing"
    SETTING_EXTRA = "setting_extra"
    SETTING_DIFFERS = "setting_differs"
    SAME = "same"


def _no_repeated_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError(f"a key is written twice: {names}")
    return dict(pairs)


class ModelPrefix(BaseModel):
    """The names one command's prefix sets and unsets, and its time limit."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    set: dict[str, str]
    unset: frozenset[str]
    time_limit: int | None

    @field_validator("unset", mode="before")
    @classmethod
    def _each_name_once(cls, value: object, info: ValidationInfo) -> object:
        """Refuse a repeated name of the JSON form before a set can drop it."""
        if info.mode != "json" or not isinstance(value, list):
            return value
        if not all(isinstance(name, str) for name in value):
            return value
        if len(set(value)) != len(value):
            raise ValueError(f"a name is unset twice: {value}")
        # A validator ahead of a strict field must hand it the field's own type.
        return frozenset(value)

    @model_validator(mode="after")
    def _set_or_unset(self) -> ModelPrefix:
        if both := sorted(self.unset.intersection(self.set)):
            raise ValueError(f"a name is both set and unset: {both}")
        return self

    @field_serializer("unset", when_used="json")
    def _one_order(self, value: frozenset[str]) -> list[str]:
        return sorted(value)

    @classmethod
    def from_wire(cls, text: str) -> ModelPrefix:
        """Read the JSON form; a key written twice is refused before it can be dropped."""
        json.loads(text, object_pairs_hook=_no_repeated_keys)
        return cls.model_validate_json(text)


__all__ = ["EnumComparison", "ModelPrefix"]
