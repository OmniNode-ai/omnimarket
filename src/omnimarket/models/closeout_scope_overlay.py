# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed overlay of the closeout sweep's scope ranking (OMN-20655)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumRankRule(StrEnum):
    """One ordered ranking rule; the overlay lists the rules in the order they decide."""

    WAITING_ON = "waiting_on"
    HAS_CONTRACT = "has_contract"
    MERGED_IN_REVIEW = "merged_in_review"


class EnumCloneLocation(StrEnum):
    """Where a repository's clone sits relative to the registry root."""

    REGISTRY_ROOT = "registry_root"  # the registry root itself is the clone
    UNDER_REGISTRY = "under_registry"  # <registry root>/<name>
    BESIDE_REGISTRY = "beside_registry"  # <registry root>/../<name>


class EnumRunningReceiptSource(StrEnum):
    """Where the proof that a repository's merge runs is read (OMN-28339)."""

    LAB_PASS = "lab_pass"
    RUNTIME_BASE_LABEL = "runtime_base_label"
    LOCK_PIN = "lock_pin"
    INSTALLED_PLUGIN = "installed_plugin"
    # The repository runs nothing: its merges need no receipt.
    EXCUSED = "excused"


class ModelPrRepository(BaseModel):
    """One repository whose merges and open PRs the closer reads, with its own default branch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    default_branch: str = Field(min_length=1)
    location: EnumCloneLocation
    # None: no source is declared, so a merge there holds its ticket.
    running_receipt: EnumRunningReceiptSource | None = None
    # The key in the plugin installation record, for an installed_plugin repository.
    plugin_id: str = ""


class ModelCloseoutScopeOverlay(BaseModel):
    """Every value the scope ranking and the bundle read; none is a constant in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    eligible_states: list[str] = Field(min_length=1)
    rank_rules: list[EnumRankRule]
    no_contract_reserve: int = Field(ge=0)
    # True: a ticket with no contract on a default branch (and no recorded post-merge condition)
    # is selected only through the reserve above, never into a free slot of the ranking.
    no_contract_only_by_reserve: bool
    bundle_max_bytes: int = Field(ge=1024)
    held_cap: int = Field(ge=0)
    waiting_cap: int = Field(ge=0)
    # OMN-23282: what the closer remembers of each examination. A ticket whose description, newest
    # closer comment and contract state are unchanged across this many of its selections has an
    # unchanged rejection, and is held out of later runs until one of them changes. The memory file
    # sits under the registry root at this relative path. Both have a default so a deployed
    # overlay written before this key still loads; the packaged overlay.yaml states them.
    hold_after_unchanged_selections: int = Field(default=1, ge=1)
    examined_memory_path: str = Field(
        default=".onex_state/closeout_examined.json", min_length=1
    )
    contract_repos: list[str]
    default_refs: list[str] = Field(min_length=1)
    no_contract_detail_prefix: str = Field(min_length=1)
    # The PR reader (OMN-20655): the repositories whose squash merges name a ticket's work, each
    # with the branch its merges land on, and what the watcher state must look like to be read.
    pr_repositories: list[ModelPrRepository] = Field(min_length=1)
    # OMN-25459: the GitHub owner of those repositories, for the closer's open-pull-request read
    # through the GitHub gateway (which names a repository OWNER/NAME). A default so a deployed
    # overlay written before this key still loads; the packaged overlay.yaml states it.
    github_owner: str = Field(default="OmniNode-ai", min_length=1)
    # A merged-commit ref for a repository not listed above (a check naming none, or another one).
    binding_default_branch: str = Field(min_length=1)
    evidence_repository: str = Field(min_length=1)
    evidence_subject_prefix: str = Field(min_length=1)
    watcher_state_schema: int = Field(ge=1)
    watcher_tick_max_age_seconds: int = Field(ge=1)
    watcher_resync_max_age_seconds: int = Field(ge=1)
    watcher_wait_seconds: int = Field(ge=0)

    def default_branches(self) -> dict[str, str]:
        """Repository name -> the branch its merges land on."""
        return {r.name: r.default_branch for r in self.pr_repositories}
