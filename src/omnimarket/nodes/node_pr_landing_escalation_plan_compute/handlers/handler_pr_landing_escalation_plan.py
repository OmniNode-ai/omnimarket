# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The escalation stage each spent PR takes in a landing tick, its delivery, and the release of a misparked cause.

Three handlers, each ``handle(request) -> result`` and pure:

* ``HandlerPrLandingEscalationPlan``: for each candidate (sorted by PR) a stage that is not superseded starts a
  conflict, triage or decide worker when the worker bounds allow it (the fixer hold, the engine, the load, the pool,
  the repository's share), with the next lease id; a PR with a lease or the decision's own action is in flight;
  a PR the bounds leave out waits with the bound named.
* ``HandlerPrLandingEscalationDeliver``: each planned stage becomes the row the tick records: a worker stage is
  skipped when its PR merged this tick, ``head-moved`` when the head is no longer the planned one, otherwise
  ``spawned`` with the start's own answer (the start is the spawn node's); a superseded stage is closed only when
  the PR is still open at the planned head and its change is already on the base (the close is the close node's).
* ``HandlerPrLandingMisparkedRelease``: a cause parked on a result the controller refuses ends as
  ``cause_not_shared`` and its members go back to per-PR workers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final

from omnimarket.nodes.node_pr_landing_escalation_plan_compute.models.model_escalation_plan import (
    OWNER,
    WORKER_STAGES,
    ModelEscalationAction,
    ModelEscalationBrief,
    ModelEscalationCandidate,
    ModelEscalationClose,
    ModelEscalationDeliverRequest,
    ModelEscalationDeliverResult,
    ModelEscalationLease,
    ModelEscalationPlanItem,
    ModelEscalationPlanRequest,
    ModelEscalationPlanResult,
    ModelEscalationRow,
    ModelEscalationSummary,
    ModelMisparkedReleaseRequest,
    ModelMisparkedReleaseResult,
)

STAMP_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%SZ"
LEASE_CLASS: Final[dict[str, str]] = {
    "conflict": "conflict_substantive",
    "triage": "real_red",
    "decide": "real_red",
}
BRIEF_CLASS: Final[dict[str, str]] = {
    "conflict": "head_cap_conflict",
    "triage": "head_cap_triage",
    "decide": "head_cap_decide",
}
SUPERSEDED_WHY_EMPTY: Final[str] = "its net diff against its base is empty"


def node_key(short: str) -> str:
    """The watcher's ``repo#n`` to the node's ``owner/repo#n``."""
    repo, _, num = short.partition("#")
    return f"{OWNER}/{repo}#{int(num)}"


def subject_repo(subject: str) -> str:
    """The ``owner/name`` of a lease subject, a PR node key or a cause key."""
    if subject.startswith("cause:"):
        return subject[len("cause:") :].rsplit(":", 1)[0]
    return subject.split("#", 1)[0]


def escalation_slot(
    request: ModelEscalationPlanRequest,
    leases: list[ModelEscalationLease],
    candidate: ModelEscalationCandidate,
) -> str:
    """Why no escalation worker may start for the candidate ('' when one may): the node's own dispatch bounds."""
    policy = request.policy
    repo = subject_repo(node_key(candidate.short))
    hold = set(request.fixer_hold)
    if "all" in hold or repo in hold:
        return "fixer_hold"
    if request.escalation_engine not in set(request.available_engines):
        return "engine"
    threshold = policy.load_pause_threshold
    if threshold is not None and request.load1 > threshold:
        return "load"
    reserve = request.reserve if candidate.reserved else 0
    if len(leases) >= policy.max_workers + reserve:
        return "pool"
    same = sum(1 for le in leases if subject_repo(le.pr) == repo)
    # Work-conserving: a repository past its bound still gets a worker while more than one share of the pool is free.
    if (
        not candidate.reserved
        and same >= policy.max_workers_per_repo
        and policy.max_workers - len(leases) <= policy.max_workers_per_repo
    ):
        return "repo_pool"
    return ""


class HandlerPrLandingEscalationPlan:
    """Plan the escalation stage each candidate takes this tick."""

    def handle(self, request: ModelEscalationPlanRequest) -> ModelEscalationPlanResult:
        now = datetime.strptime(request.now, STAMP_FORMAT).replace(tzinfo=UTC)
        leases = list(request.leases)
        next_id = request.next_lease_id
        plan: list[ModelEscalationPlanItem] = []
        buckets: dict[str, list[str]] = {
            k: []
            for k in (
                "superseded",
                "conflict",
                "triage",
                "decide",
                "waiting",
                "in_flight",
            )
        }
        for cand in sorted(request.candidates, key=lambda c: c.short):
            if not cand.head:
                continue  # unread this tick: nothing can act on it
            if cand.leased or cand.acted:
                buckets["in_flight"].append(cand.short)
                continue
            if cand.stage in WORKER_STAGES:
                why_not = cand.hold or escalation_slot(request, leases, cand)
                if why_not:
                    buckets["waiting"].append(f"{cand.short}:{why_not}")
                    continue
                lease_id = next_id
                next_id += 1
                deadline = (
                    now + timedelta(seconds=request.policy.lease_seconds)
                ).strftime(STAMP_FORMAT)
                key = node_key(cand.short)
                leases.append(
                    ModelEscalationLease(
                        pr=key,
                        lease_id=lease_id,
                        brief_class=LEASE_CLASS[cand.stage],
                        engine=request.escalation_engine,
                        dispatched_at=request.now,
                        deadline_at=deadline,
                        dispatch_head=cand.head,
                    )
                )
                brief = ModelEscalationBrief(
                    brief_class=BRIEF_CLASS[cand.stage],
                    pr=key,
                    head_sha=cand.head,
                    lease_id=lease_id,
                    engine=request.escalation_engine,
                    deadline_at=deadline,
                    stage=cand.stage,
                    base=cand.base,
                )
                plan.append(
                    ModelEscalationPlanItem(
                        stage=cand.stage,
                        short=cand.short,
                        head=cand.head,
                        base=cand.base,
                        lease_id=lease_id,
                        action=ModelEscalationAction(
                            subject=key,
                            head_sha=cand.head,
                            lease_id=lease_id,
                            brief=brief,
                        ),
                    )
                )
            else:
                plan.append(
                    ModelEscalationPlanItem(
                        stage=cand.stage,
                        short=cand.short,
                        head=cand.head,
                        base=cand.base,
                    )
                )
            buckets[cand.stage].append(cand.short)
        return ModelEscalationPlanResult(
            plan=tuple(plan),
            leases=tuple(leases),
            next_lease_id=next_id,
            summary=ModelEscalationSummary(**{k: tuple(v) for k, v in buckets.items()}),
        )


def _row(
    item: ModelEscalationPlanItem, outcome: str, detail: str
) -> ModelEscalationRow:
    return ModelEscalationRow(
        kind=f"escalation_{item.stage}",
        subject=item.short,
        head_sha=item.head,
        lease_id=item.lease_id,
        outcome=outcome,
        detail=detail[:200],
    )


class HandlerPrLandingEscalationDeliver:
    """Turn each planned stage into the row the tick records."""

    def handle(
        self, request: ModelEscalationDeliverRequest
    ) -> ModelEscalationDeliverResult:
        spawns = {s.lease_id: s for s in request.spawns}
        landed = set(request.landed)
        waiting = set(request.shared_base_wait)
        rows: list[ModelEscalationRow] = []
        spawn_leases: list[int] = []
        closes: list[ModelEscalationClose] = []
        for item in request.plan:
            short, head = item.short, item.head
            if short in waiting:
                rows.append(
                    _row(
                        item,
                        "deferred",
                        "shared red members await the landing base and fresh CI",
                    )
                )
            elif item.stage == "superseded":
                row, close = self._superseded(item, request)
                rows.append(row)
                if close is not None:
                    closes.append(close)
            elif short in landed:
                rows.append(_row(item, "skipped", "merged this tick"))
            elif (moved := request.live_heads.get(short, "")) and moved != head:
                rows.append(
                    _row(
                        item,
                        "head-moved",
                        f"{short} is at {moved[:10]}, not the {head[:10]} this stage was planned on",
                    )
                )
            else:
                spawn = spawns.get(item.lease_id) if item.lease_id is not None else None
                if item.lease_id is not None:
                    spawn_leases.append(item.lease_id)
                if spawn is not None and spawn.pid:
                    rows.append(_row(item, "spawned", f"pid={spawn.pid}"))
                else:
                    rows.append(
                        _row(
                            item,
                            "spawn-failed",
                            spawn.error if spawn else "no spawn outcome",
                        )
                    )
        return ModelEscalationDeliverResult(
            rows=tuple(rows), spawn_leases=tuple(spawn_leases), closes=tuple(closes)
        )

    @staticmethod
    def _superseded(
        item: ModelEscalationPlanItem, request: ModelEscalationDeliverRequest
    ) -> tuple[ModelEscalationRow, ModelEscalationClose | None]:
        """Close a spent PR whose change is already on its base; any other answer leaves it to the next stage."""
        facts = request.superseded.get(item.short)
        if facts is not None and facts.close_hold:
            return _row(item, "held", facts.close_hold), None
        if facts is None or facts.unread:
            return _row(item, "unread", "the PR's net diff could not be read"), None
        if facts.state.upper() != "OPEN" or facts.head != item.head:
            return _row(
                item, "moved", f"state {facts.state} head {facts.head[:12]}"
            ), None
        if facts.additions + facts.deletions == 0 or facts.changed_files == 0:
            why = SUPERSEDED_WHY_EMPTY
        elif facts.on_base is not True:
            detail = (
                "its change is not on the base"
                if facts.on_base is False
                else "whether its change is on the base could not be read"
            )
            return _row(item, "not_superseded", detail), None
        else:
            why = f"merging it into {item.base} changes nothing there"
        if not facts.claim_ok:
            return _row(item, "claim_refused", facts.claim_detail), None
        return _row(item, "close_requested", why), ModelEscalationClose(
            short=item.short, head=item.head, base=item.base, why=why
        )


class HandlerPrLandingMisparkedRelease:
    """Release the causes parked on a result the controller now refuses."""

    def handle(
        self, request: ModelMisparkedReleaseRequest
    ) -> ModelMisparkedReleaseResult:
        leased = set(request.leased)
        released: list[str] = []
        reset: list[str] = []
        for cause in request.causes:
            if cause.key in leased or not (
                cause.outcome == "external_blocker" or cause.parked_until
            ):
                continue
            if cause.last_kind != "external_blocker":
                continue
            if not (cause.refused or cause.vet_refusal):
                continue
            released.append(cause.key)
            reset.extend(cause.members)
        rows = tuple(
            ModelEscalationRow(
                kind="cause_refused",
                subject=key,
                head_sha="",
                outcome="cause_not_shared",
                detail="parked on a result the controller refuses; members back to per-PR workers",
            )
            for key in released
        )
        return ModelMisparkedReleaseResult(
            released=tuple(released), members_reset=tuple(reset), rows=rows
        )
