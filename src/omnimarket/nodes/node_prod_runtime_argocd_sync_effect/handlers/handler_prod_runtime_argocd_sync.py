# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate, then sync, production's runtime Argo CD application (OMN-20068).

Production's runtime is an Argo CD application with no automatic sync, built
from the infrastructure repository's deploy branch. Before this node the only
way to move it was a hand-run sync that ran none of the production gate's
checks. This handler is the gated path. It runs, in this order, and stops at
the first refusal without touching the application:

1. the grant: a fresh entry in the grant registry, read at the deploy branch
   of the repository that owns it, for ``runtime_lane: prod`` and exactly this
   digest, not consumed, with an absolute ``expires_at`` still ahead and
   ``approved_by`` differing from the dispatcher. Only a confirmed-UNHEALTHY
   probe of the production namespace waives it; UNKNOWN never does;
2. the stability-proven digest: a GREEN staging-green bar report, at the bar
   revision the checked-out tree declares, at most 24 hours old, covering
   exactly this digest;
3. the change-control receipt: the checked-out commit pins this digest in both
   places the runtime overlay names it, and reached the deploy branch through a
   merged pull request carrying ``Evidence-Ticket:`` and ``backmerge:`` lines,
   approved by someone other than its author and the dispatcher;
4. the rollback target: the digest production runs now is read from the live
   Deployment, and it and the candidate both carry a ``pinned-*`` registry tag;
5. the application: it still tracks the deploy branch at the runtime path,
   deploys into the production namespace and has no operation running.

Checks 2 to 5 hold on every health status (the stability proof, the
change-control receipt and the rollback target stay enforced when the grant is
waived). Only after all five does the handler start a sync, to the exact commit
it checked, wait for it, and read every runtime pod back.

Where it points (Application, namespaces, pin files, grant anchor) is a
``ModelSyncTarget`` the infrastructure repository commits, not code here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import yaml

from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.models import (
    EnumGateCheck,
    EnumProdHealth,
    EnumSyncOutcome,
    ModelCheckoutFacts,
    ModelGateCheckResult,
    ModelProdRuntimeSyncRequest,
    ModelProdRuntimeSyncResult,
)
from omnimarket.nodes.node_prod_runtime_argocd_sync_effect.protocols import (
    FactUnavailableError,
    ProtocolArgoApplication,
    ProtocolCheckout,
    ProtocolClock,
    ProtocolGrantAnchor,
    ProtocolHealthProbe,
    ProtocolImageTags,
    ProtocolLiveRuntime,
    ProtocolMainReceipts,
    ProtocolStagingGreenSource,
)

EXIT_SYNCED = 0
EXIT_BLOCKED = 1
EXIT_USAGE = 2
EXIT_SYNC_FAILED = 3

PROD_LANE = "prod"
GREEN_VERDICT = "GREEN"
STAGING_GREEN_MAX_AGE = timedelta(hours=24)
PINNED_TAG_PREFIX = "pinned-"
BUSY_PHASES = frozenset({"Running", "Terminating"})

_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_REVISION = re.compile(r"^[0-9a-f]{40}$")
_EVIDENCE_LINE = re.compile(r"Evidence-Ticket:[ \t]*OMN-\d+")
_BACKMERGE_LINE = re.compile(r"backmerge:[ \t]*#\d+")
_GRANT_FIELDS = ("grant_id", "approved_by", "expires_at", "created_at")


def _aware(value: object) -> datetime | None:
    """An absolute ISO-8601 timestamp, or None. A naive time is not absolute."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def split_image(image: str) -> tuple[str, str] | None:
    """``<repository>@sha256:<hex>`` to ``(repository, digest)``; None for a tag reference."""
    repository, sep, digest = image.strip().partition("@")
    if not sep or not _DIGEST.fullmatch(digest):
        return None
    return repository, digest


class HandlerProdRuntimeArgocdSync:
    """``handle(ModelProdRuntimeSyncRequest) -> ModelProdRuntimeSyncResult``. Every effect is injected."""

    def __init__(
        self,
        *,
        clock: ProtocolClock,
        health: ProtocolHealthProbe,
        grants: ProtocolGrantAnchor,
        staging_green: ProtocolStagingGreenSource,
        checkout: ProtocolCheckout,
        receipts: ProtocolMainReceipts,
        live: ProtocolLiveRuntime,
        image_tags: ProtocolImageTags,
        argo: ProtocolArgoApplication,
    ) -> None:
        self._clock = clock
        self._health = health
        self._grants = grants
        self._staging_green = staging_green
        self._checkout = checkout
        self._receipts = receipts
        self._live = live
        self._image_tags = image_tags
        self._argo = argo

    def handle(
        self, request: ModelProdRuntimeSyncRequest
    ) -> ModelProdRuntimeSyncResult:
        digest = request.target_digest
        target = request.target
        if (
            not _DIGEST.fullmatch(digest)
            or not request.requested_by.strip()
            or not target.grant_ref
            or target.grant_ref != target.source_revision
            or f"/{target.source_repository}" not in target.source_repo_url
        ):
            return ModelProdRuntimeSyncResult(
                outcome=EnumSyncOutcome.USAGE,
                exit_code=EXIT_USAGE,
                target_digest=digest,
                checks=(
                    ModelGateCheckResult(
                        check=EnumGateCheck.GRANT,
                        passed=False,
                        detail=(
                            "usage: target_digest must be sha256:<64 hex>, requested_by non-empty, "
                            "the grant must be read at the branch the Application deploys from, "
                            "and source_repo_url must name source_repository"
                        ),
                    ),
                ),
            )

        now = self._clock.now()
        health = self._health.probe()
        checks: list[ModelGateCheckResult] = []

        def blocked() -> ModelProdRuntimeSyncResult:
            return ModelProdRuntimeSyncResult(
                outcome=EnumSyncOutcome.BLOCKED,
                exit_code=EXIT_BLOCKED,
                target_digest=digest,
                health=health,
                checks=tuple(checks),
            )

        checks.append(self._check_grant(request, now=now, health=health))
        if not checks[-1].passed:
            return blocked()

        facts = self._checkout.facts()
        checks.append(self._check_stability(digest, facts=facts, now=now))
        if not checks[-1].passed:
            return blocked()

        checks.append(self._check_receipt(request, facts=facts))
        if not checks[-1].passed:
            return blocked()
        revision = str(facts.revision)

        rollback_check, rollback_digest = self._check_rollback(
            digest, target.runtime_repository_suffix
        )
        checks.append(rollback_check)
        if not rollback_check.passed:
            return blocked()

        checks.append(self._check_application(request))
        if not checks[-1].passed:
            return blocked()

        def failed(check: EnumGateCheck, detail: str) -> ModelProdRuntimeSyncResult:
            checks.append(
                ModelGateCheckResult(check=check, passed=False, detail=detail)
            )
            return ModelProdRuntimeSyncResult(
                outcome=EnumSyncOutcome.SYNC_FAILED,
                exit_code=EXIT_SYNC_FAILED,
                target_digest=digest,
                health=health,
                checks=tuple(checks),
                synced_revision=revision,
                rollback_digest=rollback_digest,
                mutation_started=True,
            )

        if not self._argo.start_sync(revision, request.initiated_by):
            return failed(
                EnumGateCheck.SYNC,
                f"the sync of {target.application} to {revision} did not start",
            )
        reading = self._argo.wait_synced(revision, target.sync_timeout_seconds)
        if not reading.settled:
            return failed(
                EnumGateCheck.SYNC,
                f"{target.application} did not settle at {revision} within "
                f"{target.sync_timeout_seconds}s: {reading.why_unsettled()}",
            )
        settled_detail = f"{target.application} synced to {revision}"
        if reading.prunable:
            settled_detail += (
                f"; {len(reading.prunable)} resource(s) await pruning and did not "
                f"block: {', '.join(reading.prunable)}"
            )
        checks.append(
            ModelGateCheckResult(
                check=EnumGateCheck.SYNC,
                passed=True,
                detail=settled_detail,
            )
        )

        # A workload the tree pins to its own digest on purpose keeps it; what must be
        # gone is the digest this sync replaced, and the granted one must be running.
        images = self._live.runtime_pod_images()
        on_target = [image for image in images or [] if image.endswith(f"@{digest}")]
        if not on_target:
            return failed(
                EnumGateCheck.READBACK,
                f"no runtime pod in {target.destination_namespace} runs {digest} after the sync",
            )
        left_behind = sorted(
            {image for image in images or [] if image.endswith(f"@{rollback_digest}")}
        )
        if rollback_digest != digest and left_behind:
            return failed(
                EnumGateCheck.READBACK,
                f"runtime pods still run the replaced {rollback_digest} after the sync",
            )
        checks.append(
            ModelGateCheckResult(
                check=EnumGateCheck.READBACK,
                passed=True,
                detail=f"{len(on_target)} runtime containers run {digest}; none run {rollback_digest}",
            )
        )
        return ModelProdRuntimeSyncResult(
            outcome=EnumSyncOutcome.SYNCED,
            exit_code=EXIT_SYNCED,
            target_digest=digest,
            health=health,
            checks=tuple(checks),
            synced_revision=revision,
            rollback_digest=rollback_digest,
            mutation_started=True,
        )

    # -- 1. grant -------------------------------------------------------------

    def _grant_outcome(
        self, request: ModelProdRuntimeSyncRequest, *, now: datetime
    ) -> tuple[bool, str]:
        try:
            raw = self._grants.fetch()
        except (FactUnavailableError, OSError, TimeoutError) as exc:
            return False, f"fetch_failed: the grant anchor could not be read: {exc}"
        try:
            document = yaml.safe_load(raw.decode("utf-8")) if raw.strip() else None
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            return False, f"malformed: the grant anchor is not YAML: {exc}"
        entries = document.get("entries") if isinstance(document, Mapping) else None
        if not isinstance(entries, list):
            return False, "malformed: the grant anchor has no entries list"

        matches = [
            entry
            for entry in entries
            if isinstance(entry, Mapping)
            and str(entry.get("runtime_lane")) == PROD_LANE
            and str(entry.get("target_kind", "image")) == "image"
            and str(entry.get("image_digest")) == request.target_digest
        ]
        if not matches:
            return False, (
                f"absent: no grant entry for runtime_lane={PROD_LANE!r} image_digest={request.target_digest}"
            )
        reasons: list[str] = []
        requester = request.requested_by.strip().casefold()
        for entry in matches:
            grant_id = str(entry.get("grant_id"))
            missing = [
                field
                for field in _GRANT_FIELDS
                if not str(entry.get(field) or "").strip()
            ]
            expires_at = _aware(entry.get("expires_at"))
            if missing or expires_at is None:
                reasons.append(
                    f"malformed: grant {grant_id} lacks {missing or ['an absolute expires_at']}"
                )
            elif entry.get("consumed") is True:
                reasons.append(f"consumed: grant {grant_id} was already used")
            elif str(entry["approved_by"]).strip().casefold() == requester:
                reasons.append(
                    f"self_granted: grant {grant_id} approved_by equals the dispatcher {request.requested_by!r}"
                )
            elif now > expires_at:
                reasons.append(
                    f"expired: grant {grant_id} expired at {entry['expires_at']}"
                )
            else:
                return True, (
                    f"grant {grant_id} approved_by={entry['approved_by']} expires_at={entry['expires_at']}"
                )
        return False, "; ".join(reasons)

    def _check_grant(
        self,
        request: ModelProdRuntimeSyncRequest,
        *,
        now: datetime,
        health: EnumProdHealth,
    ) -> ModelGateCheckResult:
        resolved, detail = self._grant_outcome(request, now=now)
        if resolved:
            return ModelGateCheckResult(
                check=EnumGateCheck.GRANT, passed=True, detail=f"PASS: {detail}"
            )
        if health is EnumProdHealth.UNHEALTHY:
            return ModelGateCheckResult(
                check=EnumGateCheck.GRANT,
                passed=True,
                detail=(
                    f"WAIVED (confirmed-unhealthy prod, from the node's own probe): {detail}. "
                    "Only the grant is waived; every other check still runs."
                ),
            )
        return ModelGateCheckResult(
            check=EnumGateCheck.GRANT,
            passed=False,
            detail=(
                f"BLOCKED ({detail}). health={health.value} is not confirmed unhealthy, so nothing "
                "waives the grant. A fresh grant merged to the deploy branch, approved by someone "
                "other than the dispatcher, is required."
            ),
        )

    # -- 2. stability-proven digest ------------------------------------------

    def _check_stability(
        self, digest: str, *, facts: ModelCheckoutFacts, now: datetime
    ) -> ModelGateCheckResult:
        def refuse(detail: str) -> ModelGateCheckResult:
            return ModelGateCheckResult(
                check=EnumGateCheck.STABILITY, passed=False, detail=f"BLOCKED: {detail}"
            )

        report = self._staging_green.report()
        if report is None:
            return refuse(
                "no staging-green report was resolved; an unrun bar is not a passed one"
            )
        if not facts.bar_revision or report.bar_revision != facts.bar_revision:
            return refuse(
                f"the report is at bar revision {report.bar_revision!r} and the tree being deployed "
                f"declares {facts.bar_revision!r}"
            )
        if report.verdict != GREEN_VERDICT:
            return refuse(
                f"the staging-green bar is {report.verdict!r}, not {GREEN_VERDICT!r}"
            )
        if digest not in set(report.subject_digests.values()):
            return refuse(
                f"the bar proved {sorted(set(report.subject_digests.values()))}, not {digest}"
            )
        collected = _aware(report.collected_at)
        if collected is None:
            return refuse(
                "the report records no absolute collected_at, so its age is unknown"
            )
        age = now - collected
        if age > STAGING_GREEN_MAX_AGE or age < -timedelta(minutes=5):
            return refuse(
                f"the report was collected at {report.collected_at}, outside the 24h window"
            )
        return ModelGateCheckResult(
            check=EnumGateCheck.STABILITY,
            passed=True,
            detail=f"PASS: staging-green bar GREEN for {digest}, collected {report.collected_at}",
        )

    # -- 3. change-control receipt -------------------------------------------

    def _check_receipt(
        self, request: ModelProdRuntimeSyncRequest, *, facts: ModelCheckoutFacts
    ) -> ModelGateCheckResult:
        def refuse(detail: str) -> ModelGateCheckResult:
            return ModelGateCheckResult(
                check=EnumGateCheck.RECEIPT, passed=False, detail=f"BLOCKED: {detail}"
            )

        digest = request.target_digest
        if facts.revision is None or not _REVISION.fullmatch(facts.revision):
            return refuse(
                "the commit of the checkout being deployed could not be established"
            )
        pins = {
            "common images": facts.common_runtime_digest,
            "seed Job": facts.seed_job_runtime_digest,
        }
        wrong = {name: pin for name, pin in pins.items() if pin != digest}
        if wrong:
            return refuse(
                f"{facts.revision} does not pin {digest} for the runtime: {wrong}. "
                "The reviewed pin change must reach the deploy branch before the sync"
            )
        try:
            receipt = self._receipts.read(facts.revision)
        except (FactUnavailableError, OSError, TimeoutError) as exc:
            return refuse(
                f"the pull request behind {facts.revision} could not be read: {exc}"
            )
        if receipt.base != request.target.source_revision or not receipt.merged:
            return refuse(
                f"#{receipt.number} is not a merged pull request into {request.target.source_revision}"
            )
        missing = [
            line
            for line, pattern in (
                ("Evidence-Ticket: OMN-<n>", _EVIDENCE_LINE),
                ("backmerge: #<n>", _BACKMERGE_LINE),
            )
            if not pattern.search(receipt.body)
        ]
        if missing:
            return refuse(f"#{receipt.number} body lacks {missing}")
        excluded = {receipt.author.casefold(), request.requested_by.strip().casefold()}
        independent = sorted(
            a for a in receipt.approvers if a.casefold() not in excluded
        )
        if not independent:
            return refuse(
                f"#{receipt.number} has no approval from anyone other than its author "
                f"{receipt.author!r} and the dispatcher {request.requested_by!r}"
            )
        return ModelGateCheckResult(
            check=EnumGateCheck.RECEIPT,
            passed=True,
            detail=f"PASS: {facts.revision} pins {digest}, merged by #{receipt.number}, approved by {independent}",
        )

    # -- 4. rollback target ---------------------------------------------------

    def _check_rollback(
        self, digest: str, repository_suffix: str
    ) -> tuple[ModelGateCheckResult, str | None]:
        def refuse(detail: str) -> tuple[ModelGateCheckResult, str | None]:
            return (
                ModelGateCheckResult(
                    check=EnumGateCheck.ROLLBACK,
                    passed=False,
                    detail=f"BLOCKED: {detail}",
                ),
                None,
            )

        image = self._live.live_runtime_image()
        if image is None:
            return refuse(
                "the image the live runtime Deployment runs now could not be read"
            )
        parsed = split_image(image)
        if parsed is None or not parsed[0].endswith(repository_suffix):
            return refuse(
                f"the live runtime image {image!r} is not a *{repository_suffix} digest reference"
            )
        repository, rollback = parsed
        for label, candidate in (("rollback target", rollback), ("candidate", digest)):
            tags: Sequence[str] | None = self._image_tags.tags(repository, candidate)
            if tags is None:
                return refuse(
                    f"the registry tags of the {label} {candidate} could not be read"
                )
            if not any(tag.startswith(PINNED_TAG_PREFIX) for tag in tags):
                return refuse(
                    f"the {label} {candidate} carries no {PINNED_TAG_PREFIX}* tag, so the lifecycle "
                    f"policy may expire it (tags: {sorted(tags)})"
                )
        return (
            ModelGateCheckResult(
                check=EnumGateCheck.ROLLBACK,
                passed=True,
                detail=f"PASS: rollback target {rollback} (running now), both digests pinned in the registry",
            ),
            rollback,
        )

    # -- 5. the application ---------------------------------------------------

    def _check_application(
        self, request: ModelProdRuntimeSyncRequest
    ) -> ModelGateCheckResult:
        target = request.target

        def refuse(detail: str) -> ModelGateCheckResult:
            return ModelGateCheckResult(
                check=EnumGateCheck.APPLICATION,
                passed=False,
                detail=f"BLOCKED: {detail}",
            )

        application = self._argo.read_application()
        if not isinstance(application, Mapping):
            return refuse(f"the {target.application} Application could not be read")
        expected = {
            "repoURL": target.source_repo_url,
            "path": target.source_path,
            "targetRevision": target.source_revision,
        }
        spec: Any = application.get("spec") or {}
        source: Any = spec.get("source") or {}
        drift = {
            key: source.get(key)
            for key, want in expected.items()
            if source.get(key) != want
        }
        if drift:
            return refuse(
                f"{target.application}'s source drifted from {expected}: {drift}"
            )
        namespace = (spec.get("destination") or {}).get("namespace")
        if namespace != target.destination_namespace:
            return refuse(
                f"{target.application} deploys into {namespace!r}, not {target.destination_namespace!r}"
            )
        status: Any = application.get("status") or {}
        phase = (status.get("operationState") or {}).get("phase")
        if phase in BUSY_PHASES:
            return refuse(
                f"{target.application} already has an operation {phase}; one change at a time"
            )
        return ModelGateCheckResult(
            check=EnumGateCheck.APPLICATION,
            passed=True,
            detail=(
                f"PASS: {target.application} tracks {target.source_revision} at {target.source_path}, "
                f"into {target.destination_namespace}, idle"
            ),
        )


__all__ = [
    "EXIT_BLOCKED",
    "EXIT_SYNCED",
    "EXIT_SYNC_FAILED",
    "EXIT_USAGE",
    "HandlerProdRuntimeArgocdSync",
    "split_image",
]
