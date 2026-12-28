# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Words for the declared lab apply, split before anything runs."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelApplyWords(BaseModel):
    """Either the words after the apply module name, or the stored command and its images."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    words: tuple[str, ...] = ()
    command: str | None = None
    images: tuple[tuple[str, str], ...] = ()
    factory_image: str | None = None


class ModelApplyWordsResult(BaseModel):
    """The command to run, or what the command line does with its words."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    argv: tuple[str, ...] = ()
    exit_code: int | None = None
    output: str = ""
    error: str = ""
    overlay_clone: str = ""
    ref: str = ""
    script: str = ""
    namespace: str = ""
    tier: str = ""
    scratch_root: str | None = None
    passed: tuple[str, ...] = ()
