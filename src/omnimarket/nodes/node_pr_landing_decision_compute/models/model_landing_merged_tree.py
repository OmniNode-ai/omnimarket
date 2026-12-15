# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-tree check's facts: what a PR changes, what merged into its base since it branched, and the check (OMN-21877).

A PR is proven on its own head, and its CI runs the tests its own diff selects. Two PRs proven alone can break the base
together. The collector reads the files the PR changes and the files merged into the base since the PR's merge-base,
with the tests the smart-test selection maps each side into; when the two sides share an affected area, the PR applied on
the current base head is checked on a lab host, and that check's answer is the ``check`` field.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    SHA_PATTERN,
)


class ModelLandingMergedTreeCheck(BaseModel):
    """One run of the merged tree: the PR head applied on a base head, the tests run and the verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_sha: str = Field(..., pattern=SHA_PATTERN)
    base_head: str = Field(..., pattern=SHA_PATTERN)
    tests_run: tuple[str, ...] = ()
    verdict: Literal["pass", "fail"]


class ModelLandingMergedTreeFact(BaseModel):
    """The two file sets, their test selections and the newest merged-tree check the collector read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_head: str = Field(..., pattern=SHA_PATTERN)
    merge_base: str = Field(..., pattern=SHA_PATTERN)
    pr_files: tuple[str, ...] = ()
    base_files: tuple[str, ...] = Field(
        default=(), description="Files merged into the base since the merge-base."
    )
    pr_tests: tuple[str, ...] = ()
    base_tests: tuple[str, ...] = ()
    check: ModelLandingMergedTreeCheck | None = None


__all__ = ["ModelLandingMergedTreeCheck", "ModelLandingMergedTreeFact"]
