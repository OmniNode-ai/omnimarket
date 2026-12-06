# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane work orchestrator's one overlay document (OMN-26721, plan section 12.2).

One document, one model: the orchestrator's settings, the reducer's settings and the help
chain (``help_tiers``, top level, the ruled eight tiers in order). The overlay file beside
the node is the bootstrap source; the settings store owns the document once it holds one.
``reducer.help_tiers`` does not exist: the chain is a top-level key, and the orchestrator
passes it to the reducer as an input when a workflow starts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Self

import yaml
from omnibase_core.models.lane_work import ModelLaneHelpTier
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.nodes.node_lane_work_reducer.models.model_lane_work_reducer_config import (
    DEFAULT_DEADLINE_SECONDS,
    ModelLaneWorkReducerConfig,
)

_EXAMPLE = (
    Path(__file__).resolve().parents[2]
    / "nodes"
    / "node_lane_work_orchestrator"
    / "overlay.example.yaml"
)


class ModelLaneWorkReducerSettings(BaseModel):
    """The reducer's bounds: repeat bound, help budget, deadlines (wait budget included)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repeat_bound: int = Field(default=2, ge=1, description="Same failure twice.")
    help_budget: int = Field(default=3, ge=0, description="Help episodes per workflow.")
    deadline_seconds: dict[str, int] = Field(
        default_factory=lambda: dict(DEFAULT_DEADLINE_SECONDS)
    )


class ModelLaneWorkerStartSettings(BaseModel):
    """How the start_worker step becomes a real lab worker.

    The orchestrator sends one lab work unit (the lab-run command topic the pool hosts serve)
    whose argv is ``argv`` with the placeholders ``{lane}``, ``{workflow_id}``, ``{repo}``,
    ``{pr_number}``, ``{ticket}``, ``{change_ref}``, ``{worker_tier}``, ``{model}`` and ``{brief_file}`` (the path
    the brief writer answered with) filled in.
    ``max_live_workers`` is the lane cap: a start that would put more live workflows than that
    on the bus is refused before any workflow begins.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_host: str = Field(
        ..., min_length=1, description="Pool host that runs the launcher."
    )
    repo: str = Field(
        ..., min_length=3, description="owner/name of the launcher's repository."
    )
    commit_sha: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{40}$",
        description="Launcher revision the pool host checks out; the settings store row holds it.",
    )
    start_overlay_path: str | None = Field(
        default=None, min_length=1, description="{start_overlay_path} in argv."
    )
    ledger_path: str | None = Field(
        default=None, min_length=1, description="{ledger_path} in argv."
    )
    pool_snapshot_path: str | None = Field(
        default=None, min_length=1, description="{pool_snapshot_path} in argv."
    )
    brief_path: str | None = Field(
        default=None,
        min_length=1,
        description="Directory the brief writer writes the worker brief under; the launch argv reads the file as {brief_file}.",
    )
    argv: tuple[str, ...] = Field(..., min_length=1)
    need_tools: tuple[str, ...] = ()
    timeout_seconds: int = Field(default=600, ge=1, le=7200)
    max_live_workers: int = Field(default=4, ge=1)

    def host_values(self) -> dict[str, str]:
        """The host facts the settings store holds, by the placeholder that names each."""
        named = {
            "start_overlay_path": self.start_overlay_path,
            "ledger_path": self.ledger_path,
            "pool_snapshot_path": self.pool_snapshot_path,
            "brief_path": self.brief_path,
        }
        return {key: value for key, value in named.items() if value is not None}

    def unset(self) -> tuple[str, ...]:
        """Settings the launch needs and the store has not given: the sha, each host path argv names, and the brief directory."""
        owed = [] if self.commit_sha is not None else ["commit_sha"]
        have = self.host_values()
        for key in ("start_overlay_path", "ledger_path", "pool_snapshot_path"):
            if "{" + key + "}" in "".join(self.argv) and key not in have:
                owed.append(key)
        if "brief_path" not in have:
            owed.append("brief_path")
        return tuple(owed)


class ModelLaneWorkOrchestratorOverlay(BaseModel):
    """Proof commands by repository, the requesting host and lane, the proof host, the
    reducer's bounds and the help chain."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    requesting_host: str = Field(..., min_length=1)
    requesting_lane: str = Field(..., min_length=1)
    proof_target_host: str = Field(
        ..., min_length=1, description="Where a proof runs when placement names none."
    )
    default_wait_seconds: int = Field(default=60, ge=1)
    decision_owner: str = Field(default="orchestrator session", min_length=1)
    proof_commands: dict[str, tuple[str, ...]] = Field(
        ..., description="Repository name (or default) to the proof argv."
    )
    worker_start: ModelLaneWorkerStartSettings | None = Field(
        default=None,
        description=(
            "How the start_worker step launches a lab worker, and the lane cap. A document that holds none "
            "(the one on the settings main branch) loads, and a start against it is refused with worker_start_unset."
        ),
    )
    reducer: ModelLaneWorkReducerSettings = Field(
        default_factory=ModelLaneWorkReducerSettings
    )
    help_tiers: tuple[ModelLaneHelpTier, ...] = Field(
        default=(), description="The responder chain, rank one first."
    )

    @model_validator(mode="after")
    def _chain_is_usable(self) -> Self:
        names = [tier.name for tier in self.help_tiers]
        if len(set(names)) != len(names):
            raise ValueError("help_tiers names a tier twice")
        return self

    def reducer_config(self) -> ModelLaneWorkReducerConfig:
        """The reducer's input: its bounds with the chain, copied into a workflow at start."""
        return ModelLaneWorkReducerConfig(
            repeat_bound=self.reducer.repeat_bound,
            help_budget=self.reducer.help_budget,
            deadline_seconds=dict(self.reducer.deadline_seconds),
            help_tiers=self.help_tiers,
        )


def load_orchestrator_overlay(
    path: Path | None = None,
) -> ModelLaneWorkOrchestratorOverlay:
    """Read the overlay file (the bootstrap source) into the model."""
    text = (path or _EXAMPLE).read_text(encoding="utf-8")
    return ModelLaneWorkOrchestratorOverlay.model_validate(yaml.safe_load(text))


__all__: list[str] = [
    "ModelLaneWorkOrchestratorOverlay",
    "ModelLaneWorkReducerSettings",
    "ModelLaneWorkerStartSettings",
    "load_orchestrator_overlay",
]
