# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the placement gate's variables snapshot through (OMN-25070).

The record is the trimmed schema-1 snapshot the private-repo runner-placement hook reads: which repositories are
private, and for the organisation scope and each repository scope the runner label variables only. A variable whose
name is not a runner label's (``*RUNS_ON*``, ``*RUNNER*``) is refused, so a credential cannot reach the store by
riding in a scope. The record is dated by its oldest read; the hook refuses one older than its own bound.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

#: The one shape of a runner label variable's name; anything else is not the snapshot's business.
RUNNER_LABEL_VARIABLE = re.compile(r"^[A-Za-z0-9_]*(RUNS_ON|RUNNER)[A-Za-z0-9_]*$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_VISIBILITIES = frozenset({"public", "private", "internal"})


def trim_scope(values: dict[str, str]) -> dict[str, str]:
    """The runner label variables of one scope, nothing else."""
    return {k: v for k, v in values.items() if RUNNER_LABEL_VARIABLE.match(k)}


class ModelPrrpVariablesSnapshotOverlay(BaseModel):
    """The whole store document: schema 1, the read's date, visibility per repository, runner variables per scope."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    # The file the hook reads names this key ``schema``, which a model attribute may not.
    schema_version: int = Field(default=1, alias="schema", ge=1, le=1)
    captured_at: str
    visibility: dict[str, str]
    scopes: dict[str, dict[str, str]]

    @field_validator("captured_at")
    @classmethod
    def _dated(cls, value: str) -> str:
        if not _STAMP.match(value):
            raise ValueError("captured_at must be YYYY-MM-DDTHH:MM:SSZ")
        return value

    @field_validator("visibility")
    @classmethod
    def _known_visibility(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = sorted(v for v in value.values() if v not in _VISIBILITIES)
        if unknown:
            raise ValueError(f"unknown visibility {unknown}")
        return value

    @field_validator("scopes")
    @classmethod
    def _runner_labels_only(
        cls, value: dict[str, dict[str, str]]
    ) -> dict[str, dict[str, str]]:
        bad = sorted(
            f"{scope}:{name}"
            for scope, variables in value.items()
            for name in variables
            if not RUNNER_LABEL_VARIABLE.match(name)
        )
        if bad:
            raise ValueError(f"not runner label variables: {bad}")
        return value
