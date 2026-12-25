# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and fact models of the gated runtime Argo CD sync (OMN-20068)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumProdHealth(StrEnum):
    """Health of the production namespace as the node's own probe resolved it. Never caller-supplied."""

    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class EnumSyncOutcome(StrEnum):
    """How one dispatch ended. Only SYNCED means production moved and was read back."""

    SYNCED = "synced"
    BLOCKED = "blocked"
    USAGE = "usage"
    SYNC_FAILED = "sync_failed"


class EnumGateCheck(StrEnum):
    """The checks, in the order the handler runs them."""

    GRANT = "grant"
    STABILITY = "stability_proven_digest"
    RECEIPT = "change_control_receipt"
    ROLLBACK = "rollback_target"
    APPLICATION = "application"
    SYNC = "sync"
    READBACK = "readback"


class ModelGateCheckResult(BaseModel):
    """One check's verdict and the reason, in words a reviewer can act on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check: EnumGateCheck
    passed: bool
    detail: str


class ModelSyncTarget(BaseModel):
    """Where the sync points. Read from a file in the reviewed deploy-branch tree, never from argv.

    The node is generic: the infrastructure repository declares its own Application,
    namespaces, pin files and grant anchor in one committed file, and the workflow
    that runs the node reads it from the checkout it deploys.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    application: str
    application_namespace: str
    source_repository: str = Field(
        description="owner/name on GitHub of the tree the Application tracks"
    )
    source_repo_url: str = Field(
        description="the Application's spec.source.repoURL; must name source_repository"
    )
    source_path: str
    source_revision: str
    destination_namespace: str
    runtime_deployment: str
    runtime_repository_suffix: str = Field(
        description="e.g. /runtime: the image repository's last path part"
    )
    grant_repository: str
    grant_path: str
    grant_ref: str
    common_kustomization: str
    runtime_kustomization: str
    seed_job: str
    bar_engine: str
    github_api_url: str
    command_timeout_seconds: int = Field(gt=0)
    sync_timeout_seconds: int = Field(gt=0)
    poll_seconds: int = Field(gt=0)


class ModelProdRuntimeSyncRequest(BaseModel):
    """What the dispatcher names, plus the committed target. Every other fact is resolved by effects.

    ``target_digest`` is the runtime digest the dispatcher intends to promote. The
    node refuses unless the grant, the staging-green report and the checked-out
    tree all name exactly this digest.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_digest: str
    requested_by: str
    initiated_by: str = Field(
        description="Who the Argo CD operation is attributed to, e.g. the workflow run."
    )
    target: ModelSyncTarget


class ModelStagingGreenReport(BaseModel):
    """The fields of the staging-green bar report the stability premise reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    bar_revision: str | None = None
    verdict: str | None = None
    subject_digests: dict[str, str] = Field(default_factory=dict)
    collected_at: str | None = None


class ModelCheckoutFacts(BaseModel):
    """What the checked-out deploy-branch tree says. Read from the tree itself."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    revision: str | None
    common_runtime_digest: str | None
    seed_job_runtime_digest: str | None
    bar_revision: str | None


class ModelMainMergeReceipt(BaseModel):
    """The pull request that brought the checked-out commit onto main."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    base: str
    merged: bool
    author: str
    body: str
    approvers: tuple[str, ...] = ()


class ModelProdRuntimeSyncResult(BaseModel):
    """Every check's verdict, and what moved. ``synced`` is True only after a readback."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumSyncOutcome
    exit_code: int
    target_digest: str
    health: EnumProdHealth | None = None
    checks: tuple[ModelGateCheckResult, ...] = ()
    synced_revision: str | None = None
    rollback_digest: str | None = None
    mutation_started: bool = False


class ModelSyncWait(BaseModel):
    """One reading of the application while the sync node waits for it to settle.

    ``settled`` is the verdict. An application is settled once its operation
    succeeded at the requested revision and it is Healthy, with nothing in the
    deployed set out of sync. A resource Argo reports OutOfSync only because it
    awaits pruning is recorded in ``prunable`` and never blocks: a superseded
    resource does not prune itself, so waiting for the application-level
    ``Synced`` would never return (OMN-28219).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    settled: bool
    phase: str | None = None
    sync_status: str | None = None
    health_status: str | None = None
    synced_revision: str | None = None
    blocking: tuple[str, ...] = Field(
        default=(),
        description="Resources out of sync that do not await pruning, as kind/name.",
    )
    prunable: tuple[str, ...] = Field(
        default=(),
        description="Resources out of sync only because they await pruning.",
    )

    def why_unsettled(self) -> str:
        """One line naming what is not settled, for a refusal a reader can act on."""
        parts: list[str] = []
        if self.phase != "Succeeded":
            parts.append(f"operation phase {self.phase or 'unknown'}")
        if self.health_status != "Healthy":
            parts.append(f"health {self.health_status or 'unknown'}")
        if self.blocking:
            parts.append("out of sync: " + ", ".join(self.blocking))
        if self.prunable:
            parts.append("awaiting pruning (not blocking): " + ", ".join(self.prunable))
        return "; ".join(parts) or "no reading"


__all__ = [
    "EnumGateCheck",
    "EnumProdHealth",
    "EnumSyncOutcome",
    "ModelCheckoutFacts",
    "ModelGateCheckResult",
    "ModelMainMergeReceipt",
    "ModelProdRuntimeSyncRequest",
    "ModelProdRuntimeSyncResult",
    "ModelStagingGreenReport",
    "ModelSyncTarget",
    "ModelSyncWait",
]
