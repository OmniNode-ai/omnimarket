# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller's own state, as the decision reads and returns it.

The controller is the single writer of this state. Each tick it passes the
state it last wrote in with the facts, and writes the ``next_state`` of the
decision back before it performs any action (write-ahead): a crash after the
write loses actions, never records. Every record is keyed by ``repo#pr``, and
a head is always a field, never part of a key (R7). A shared cause is keyed by
its cause key, ``cause:<owner>/<repo>:<signature>``, and its lease lives in the
same lease space as a PR's.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingBriefClass,
    EnumLandingEngine,
    EnumLandingExternalBlockerKind,
    EnumLandingOutcome,
    EnumLandingOutcomeReason,
    EnumLandingRebuildStatus,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_exhaustion_owner import (
    ModelLandingExhaustionOwner,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_upstream_hold import (
    ModelLandingUpstreamHold,
)

PR_KEY_PATTERN = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*$"
REPO_PATTERN = r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
SHA_PATTERN = r"^[0-9a-f]{40}$"
KEY_PATTERN = r"^[0-9a-f]{64}$"
SIGNATURE_PATTERN = r"^[0-9a-f]{12}$"
CAUSE_KEY_PATTERN = r"^cause:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+:[0-9a-f]{12}$"
SUBJECT_PATTERN = (
    r"^(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*"
    r"|cause:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+:[0-9a-f]{12})$"
)


class ModelLandingMemberRef(BaseModel):
    """One companion member: ``repo#pr`` at the head its evidence was stamped for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    head_sha: str = Field(..., pattern=SHA_PATTERN)


class ModelLandingLease(BaseModel):
    """The one lease of one PR or one cause (R7). Released only by confirmed termination.

    ``pr`` is the subject: ``repo#pr``, or a cause key for a cause worker,
    whose dispatch head is the head of its first member.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=SUBJECT_PATTERN)
    lease_id: int = Field(..., ge=1)
    brief_class: EnumLandingBriefClass
    engine: EnumLandingEngine
    dispatched_at: datetime
    deadline_at: datetime
    dispatch_head: str = Field(..., pattern=SHA_PATTERN)
    seen_heads: tuple[str, ...] = Field(
        ...,
        min_length=1,
        description="Every head seen while the lease was live, dispatch head first.",
    )
    last_seen_head: str = Field(..., pattern=SHA_PATTERN)
    dispatch_red_checks: tuple[str, ...] = ()
    result_recorded_at: datetime | None = None
    kill_sent_tick: int | None = None
    revoked: bool = False
    stuck: bool = False


class ModelLandingVerdictRerun(BaseModel):
    """A rerun spent on this member head for this external check verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_sha: str = Field(..., pattern=SHA_PATTERN)
    check: str = Field(..., min_length=1)
    verdict_id: str = Field(..., min_length=1)


_SHARED_RED_RECORD_FIELDS = (
    "update_base_heads",
    "conflict_head",
    "conflict_since",
    "dirty_msg_heads",
    "unworked_red_since",
    "blocked_signatures",
)


class ModelLandingPrRecord(BaseModel):
    """Everything the controller remembers about one PR between ticks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    outcome: EnumLandingOutcome | None = None
    reason: EnumLandingOutcomeReason = EnumLandingOutcomeReason.NONE
    blocker_fingerprint: str = Field(
        default="",
        description="The fingerprint recorded with the last outcome (R8).",
    )
    awaiting_head: str | None = Field(
        default=None,
        description="The head of a verified fix_submitted, owned by the controller until it lands.",
    )
    attempt_red_checks: tuple[str, ...] = Field(
        default=(),
        description="Checks that were red on the head the last fix attempt was dispatched on.",
    )
    ladder_index: int = Field(
        default=0, ge=0, description="Next engine on the R1 ladder."
    )
    parked_head: str | None = Field(
        default=None, description="Set while parked escalation_exhausted."
    )
    parked_fingerprint: str = ""
    blocked_head: str | None = Field(
        default=None,
        description=(
            "The latest blocked dispatch head. One confirmed block or two consecutive "
            "bare blocks at the same head and red set park it."
        ),
    )
    blocked_red_checks: tuple[str, ...] = Field(
        default=(),
        description="The red checks at blocked_head when the worker ended blocked.",
    )
    blocked_reason: str = Field(
        default="", description="The worker's reason or the evidence for the block."
    )
    blocked_signatures: tuple[tuple[str, str], ...] = Field(
        default=(), description="Check names and known failure signatures at the block."
    )
    exhaustion_owner: ModelLandingExhaustionOwner | None = None
    upstream_hold: ModelLandingUpstreamHold | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "OMN-26208: the upstream change the last worker's upstream_open result named, with the "
            "head it had then; no fix worker goes while it reads open at that head."
        ),
    )
    rerun_heads: tuple[str, ...] = Field(
        default=(), description="Heads that already had their one whole-run rerun (R5)."
    )
    proof_heads: tuple[str, ...] = Field(
        default=(),
        description="Heads a proof worker was already dispatched for (OMN-26736).",
    )
    update_heads: tuple[str, ...] = Field(
        default=(), description="Heads the controller already updated from the base."
    )
    update_base_heads: tuple[str, ...] = Field(
        default=(),
        description=(
            "Base heads this PR was already updated onto because its reds read green "
            "there: one update per base head, whatever the PR head is."
        ),
    )
    conflict_head: str | None = Field(
        default=None, description="The head whose DIRTY reading conflict_since dates."
    )
    conflict_since: datetime | None = Field(
        default=None,
        description="When a shared-red cause PR's head first read DIRTY, on conflict_head.",
    )
    dirty_msg_heads: tuple[str, ...] = Field(
        default=(),
        description="Heads of a shared-red cause PR already raised as DIRTY too long.",
    )
    unworked_red_since: datetime | None = Field(
        default=None,
        description=(
            "OMN-28126: when this PR was first read red with a base update owed and no "
            "worker on it; a green head, a lease or a hold clears it."
        ),
    )
    update_no_new_commits_at: datetime | None = Field(
        default=None, description="Latest no-new-commits response already retried."
    )
    verdict_reruns: tuple[ModelLandingVerdictRerun, ...] = ()
    stale_refreshes: int = Field(
        default=0,
        ge=0,
        description="Update-branch refreshes sent for stale cancelled copies (bounded).",
    )
    cross_repo_owner: str | None = Field(
        default=None,
        pattern=PR_KEY_PATTERN,
        description=(
            "The change in another repository this PR's red waits on, while the "
            "controller sends it no worker (OMN-23345)."
        ),
    )

    @model_serializer(mode="wrap")
    def _omit_unset_shared_red_fields(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Leave the OMN-26213 fields out of the dump while they hold their default.

        A record that never met a shared-red cause PR or a red head refreshed per
        base head dumps byte-equal to what it dumped before those fields existed,
        so the recorded decisions of every earlier test stay the capture's.
        """
        dumped: dict[str, Any] = handler(self)
        for name in _SHARED_RED_RECORD_FIELDS:
            if dumped.get(name) in ((), [], None):
                dumped.pop(name, None)
        return dumped


class ModelLandingRebuildRecord(BaseModel):
    """One companion rebuild request, keyed by its idempotency key K (R2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., pattern=KEY_PATTERN)
    target_repo: str = Field(..., pattern=REPO_PATTERN)
    members: tuple[ModelLandingMemberRef, ...] = Field(..., min_length=1)
    old_companion: str | None = Field(default=None, pattern=PR_KEY_PATTERN)
    status: EnumLandingRebuildStatus
    attempts: int = Field(..., ge=1)
    delivered_tick: int | None = None
    run_id: str | None = None
    next_retry_tick: int | None = None
    replacement: str | None = Field(default=None, pattern=PR_KEY_PATTERN)
    producer_release: str = ""


class ModelLandingUncovered(BaseModel):
    """A member a rebuild dropped while it was suspended (R2 rule 3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    target_repo: str = Field(..., pattern=REPO_PATTERN)


class ModelLandingEligibilityRerun(BaseModel):
    """A member owed one whole eligibility rerun after its companion merged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str = Field(..., pattern=PR_KEY_PATTERN)
    companion: str = Field(..., pattern=PR_KEY_PATTERN)


class ModelLandingCausePair(BaseModel):
    """One (check, signature) a shared cause carries, with one example annotation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str = Field(..., min_length=1)
    signature: str = Field(..., pattern=SIGNATURE_PATTERN)
    example: str = Field(
        default="", description="One member's annotation text for this pair."
    )
    members: int = Field(default=0, ge=0, description="PRs sharing the pair.")


class ModelLandingCauseAttempt(BaseModel):
    """One spent attempt of a cause: who ran it and how it ended.

    The default ladder hands these to the diagnosis brief and to the ticket
    filed when the ladder is spent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    engine: EnumLandingEngine
    outcome: EnumLandingOutcome
    reason: EnumLandingOutcomeReason = EnumLandingOutcomeReason.NONE
    blocker_kind: EnumLandingExternalBlockerKind | None = None
    blocker_ref: str | None = None


class ModelLandingCauseRecord(BaseModel):
    """Everything the controller remembers about one shared cause between ticks.

    Upserted by cause key. ``attempts`` and ``spawn_failures`` count within one
    park episode. A cause parked after its attempts are spent (the default
    ladder) ends its park when its repo's base head differs from
    ``parked_base_head``, or on a RELEASE row naming the cause; with no base
    head read at the park it ends at ``parked_until`` instead. A cause parked on
    a blocker only the operator can clear (``operator_need``) ends on the
    RELEASE row alone. The next episode starts from zero. ``escalated`` is the
    dedupe key of the one operator escalation of the current park, ``ticketed``
    of the one ticket filed for the cause.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str = Field(..., pattern=CAUSE_KEY_PATTERN)
    repo: str = Field(..., pattern=REPO_PATTERN)
    pairs: tuple[ModelLandingCausePair, ...] = ()
    members: tuple[ModelLandingMemberRef, ...] = Field(..., min_length=1)
    attempts: int = Field(default=0, ge=0)
    exhaustion_owner: ModelLandingExhaustionOwner | None = None
    spawn_failures: int = Field(default=0, ge=0)
    outcome: EnumLandingOutcome | None = None
    reason: EnumLandingOutcomeReason = EnumLandingOutcomeReason.NONE
    fix_ref: str | None = Field(default=None, pattern=PR_KEY_PATTERN)
    fix_head: str | None = Field(default=None, pattern=SHA_PATTERN)
    rerun_at: datetime | None = Field(
        default=None, description="When the reruns after the fix merged were emitted."
    )
    rerun_heads: tuple[ModelLandingMemberRef, ...] = Field(
        default=(), description="Member heads already rerun for this cause."
    )
    parked_until: datetime | None = Field(
        default=None,
        description=(
            "Set while parked: the park's start plus cause_park_hours. It names "
            "the park episode; the park does not lapse by the clock unless no "
            "base head was read when it began."
        ),
    )
    parked_base_head: str | None = Field(
        default=None,
        pattern=SHA_PATTERN,
        description="The repo's base head when the cause parked; None if unread.",
    )
    not_shared_base_head: str | None = Field(
        default=None,
        pattern=SHA_PATTERN,
        description=(
            "The repo's base head when a worker answered cause_not_shared; None "
            "if unread. While the base head read now equals it, the verdict holds "
            "the key whatever the member set or the member heads do."
        ),
    )
    escalated: str | None = Field(
        default=None, description="<cause key>@<parked_until> of the last escalation."
    )
    ticketed: str | None = Field(
        default=None,
        description="<cause key>@<parked_until> of the one ticket filed; kept across base-head retries.",
    )
    operator_need: EnumLandingExternalBlockerKind | None = Field(
        default=None,
        description="A decision, approval or credential blocker a worker returned.",
    )
    history: tuple[ModelLandingCauseAttempt, ...] = Field(
        default=(), description="The attempts spent, oldest first, bounded."
    )


class ModelLandingControllerState(BaseModel):
    """The controller's state file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    last_tick: int = Field(default=0, ge=0)
    next_lease_id: int = Field(default=1, ge=1)
    leases: tuple[ModelLandingLease, ...] = ()
    records: tuple[ModelLandingPrRecord, ...] = ()
    revoked_lease_ids: tuple[int, ...] = ()
    token_holder: str | None = Field(default=None, pattern=PR_KEY_PATTERN)
    draining_repos: tuple[str, ...] = ()
    observe_only_repos: tuple[str, ...] = ()
    rebuilds: tuple[ModelLandingRebuildRecord, ...] = ()
    uncovered: tuple[ModelLandingUncovered, ...] = ()
    eligibility_reruns: tuple[ModelLandingEligibilityRerun, ...] = ()
    close_requested: tuple[str, ...] = ()
    causes: tuple[ModelLandingCauseRecord, ...] = ()


__all__: list[str] = [
    "CAUSE_KEY_PATTERN",
    "KEY_PATTERN",
    "PR_KEY_PATTERN",
    "REPO_PATTERN",
    "SHA_PATTERN",
    "SIGNATURE_PATTERN",
    "SUBJECT_PATTERN",
    "ModelLandingCauseAttempt",
    "ModelLandingCausePair",
    "ModelLandingCauseRecord",
    "ModelLandingControllerState",
    "ModelLandingEligibilityRerun",
    "ModelLandingLease",
    "ModelLandingMemberRef",
    "ModelLandingPrRecord",
    "ModelLandingRebuildRecord",
    "ModelLandingUncovered",
    "ModelLandingVerdictRerun",
]
