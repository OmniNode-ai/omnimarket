# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which engine answered a scored try (OMN-24170)."""

from __future__ import annotations

from enum import StrEnum


class EnumEvalEngine(StrEnum):
    """The engine that produced the answer being scored."""

    LOCAL = "local"
    GLM = "glm"
    CODEX = "codex"
    CLAUDE = "claude"
    #: An rsd try that no model answered, and one whose model is not known (OMN-28551).
    #: Neither counts for a model.
    NO_MODEL = "no_model"
    UNKNOWN = "unknown"


__all__ = ["EnumEvalEngine"]
