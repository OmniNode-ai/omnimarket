# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``review_voter_models`` overlay through (OMN-28153).

One model id per pull request review voter, keyed by the voter's name. The ids are a deployment's own
settings, so none is written here: moving the reviewers to a new model is a set of these rows.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelReviewVoterModelsOverlay(BaseModel):
    """The ``review_voter_models`` overlay: the model id each review voter runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = 1
    models: dict[str, str] = Field(default_factory=dict)
