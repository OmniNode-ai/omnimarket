# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings, request and result of the RSD version decision (OMN-28202)."""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

#: A version name is one word: the runner copies it into one ledger cell.
VersionName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][\w.-]*$")]


class ModelRsdDigitRule(BaseModel):
    """Which last digits of a ticket number are control, version 1.1 and version 2."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    control: tuple[int, ...]
    v11: tuple[int, ...]
    v2: tuple[int, ...]

    @model_validator(mode="after")
    def _each_digit_once(self) -> Self:
        placed = sorted((*self.control, *self.v11, *self.v2))
        if placed != list(range(10)):
            raise ValueError(
                f"the digit rule must place each digit 0 to 9 exactly once, not {placed}"
            )
        return self


class ModelRsdVersionNames(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    control: VersionName
    v11: VersionName
    v2: VersionName


class ModelRsdSettings(BaseModel):
    """The settings in force: the node contract's defaults with the settings store's override."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    split_enabled: bool
    digit_rule: ModelRsdDigitRule
    version_names: ModelRsdVersionNames
    #: The text of the version 2 steps, one launch line each; ``<ticket>`` is filled with the job's ticket.
    v2_steps: str = Field(min_length=1)


class ModelRsdSettingsOverride(BaseModel):
    """The ``rsd_version`` settings document: each field it names replaces the contract's default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    split_enabled: bool | None = None
    digit_rule: ModelRsdDigitRule | None = None
    version_names: ModelRsdVersionNames | None = None
    v2_steps: str | None = Field(default=None, min_length=1)


class ModelRsdVersionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str = Field(pattern=r"^OMN-\d+$")
    settings: ModelRsdSettings
    #: False for a read-only job: it is named its version and given no steps.
    code_job: bool = True


class ModelRsdVersionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    version: str
    #: The lines the job's launch text ends with; the first is ``rsd-version: <version>``.
    launch_lines: tuple[str, ...]
