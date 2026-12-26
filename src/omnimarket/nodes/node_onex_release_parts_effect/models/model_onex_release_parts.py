# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Requests and results of node_onex_release_parts_effect (OMN-26620 AC238).

Every value the release run can set is a field here, so the program asks no question of
the computer that its caller did not put in.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)


class ModelOnexPartsWriteRequest(_Frozen):
    """Where the list of the parts is chosen from and where it goes."""

    package_dir: Path = Field(description="The folder of the package omninode-onex.")
    folder: Path = Field(description="Where the listed files are loaded.")
    index_url: str = Field(description="Package index JSON API base.")
    notes: Path = Field(description="The release notes that hold the news lines.")


class ModelOnexPartsWriteResult(_Frozen):
    """What was listed."""

    text: str = Field(description="The parts and megabytes for each system.")


class ModelOnexPartsCheckWheelRequest(_Frozen):
    """The built package that must hold the written list."""

    package_dir: Path = Field(description="The folder of the package omninode-onex.")
    dist: Path = Field(description="The folder of the built package.")


class ModelOnexPartsCheckWheelResult(_Frozen):
    """That the wheel holds the list."""

    text: str = Field(description="One sentence that names the wheel.")


class ModelOnexReleaseTryRequest(_Frozen):
    """The release that is tried before anything is published."""

    dist: Path = Field(description="One wheel of onex and install.sh.")
    index_url: str = Field(description="The index that holds the release before.")
    parts_folder: Path | None = Field(
        default=None, description="Where the listed files were already loaded."
    )
    time_limit: float = Field(description="Seconds that one command gets.")
    work: Path | None = Field(
        default=None, description="Kept when given; otherwise a folder that goes."
    )


class ModelOnexReleaseTryResult(_Frozen):
    """That the release works."""

    text: str = Field(description="One sentence that says so.")
