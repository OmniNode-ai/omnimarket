# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lease revoke node (OMN-27683): the landing controller's eight pre-decision revocations.

The handler reads the request's leases, probes, files, results, heads and scope, applies the eight revocation steps in order,
and returns the revoked lease ids, the revocation rows, the journal rows and the results the decision may still read.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from omnimarket.models.pr_landing_lease_revoke import (
    ModelRevokeFiles,
    ModelRevokeLease,
    ModelRevokeProbe,
    ModelRevokeRequest,
    ModelRevokeResult,
    ModelRevokeRow,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

_SHA40 = re.compile(r"^[0-9a-fA-F]{40}$")
_ROUTE_REFUSED = re.compile(
    r"^route-(refused|unavailable):([a-z0-9_-]+)$", re.IGNORECASE
)
_HOST_TOOLS_REFUSED = re.compile(
    r"hook-(?:[a-z]+-)*(?:parse|syntax)"
    r"|(?:parse|syntax)-(?:[a-z]+-)*hook"
    r"|^no-bash\b"
    r"|bash-(?:[a-z]+-)*refused"
    r"|refused-(?:[a-z]+-)*(?:pretooluse-)?hook",
    re.IGNORECASE,
)

_NO_ATTEMPT_KINDS = frozenset({"waiting_ci", "blocked"})
_CAUSE_PREFIX = "cause:"
_SKIP_CAUSE_UNLESS = frozenset(
    {"host_tools_refused", "lab_capacity_unavailable", "ci_context_stale"}
)


@runtime_checkable
class ProtocolLeaseRevokeWriter(Protocol):
    """Port the handler calls to persist each revoked lease id."""

    def revoke(self, lease_id: int) -> None: ...


# A Protocol is the container's service key; it is never instantiated here.
WRITER_PROTOCOL: type[Any] = ProtocolLeaseRevokeWriter


class InMemoryLeaseRevokeWriter:
    """In-memory adapter: records revoked lease ids in order."""

    def __init__(self) -> None:
        self.revoked: list[int] = []

    def revoke(self, lease_id: int) -> None:
        self.revoked.append(lease_id)


def _is_sha40(value: str) -> bool:
    return bool(_SHA40.match(value))


def _short_key(pr: str) -> str:
    return pr.split("/", 1)[-1]


def _is_cause(pr: str) -> bool:
    return pr.startswith(_CAUSE_PREFIX)


def _repo_from_pr(pr: str) -> str:
    if _is_cause(pr):  # cause:<owner>/<repo>:<signature>
        return pr[len(_CAUSE_PREFIX) :].rsplit(":", 1)[0].split("/", 1)[-1]
    return _short_key(pr).partition("#")[0]


def _deadline_passed(now: str, deadline_at: str) -> bool:
    if not deadline_at:
        return True
    return now >= deadline_at


def _classify_no_attempt(
    result_kind: str,
    extra: dict[str, Any],
) -> str | None:
    """Return the no-attempt sub-kind, or None to skip."""
    if result_kind == "waiting_ci":
        return "waiting_ci"
    if result_kind == "blocked":
        reason = str(extra.get("reason", ""))
        if reason.startswith("nothing_to_fix"):
            return "nothing_to_fix"
        delegation = str(extra.get("delegation_reason", ""))
        m = _ROUTE_REFUSED.match(delegation)
        if m:
            raw = m.group(2).lower().replace("_", "-")
            if _HOST_TOOLS_REFUSED.search(raw):
                return "host_tools_refused"
        if reason in ("lab_capacity_unavailable", "ci_context_stale"):
            return reason
    return None


class HandlerPrLandingLeaseRevoke:
    """Applies the eight pre-decision revocations and returns the result."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelRevokeRequest) -> ModelRevokeResult:
        now = request.now
        leases_by_id: dict[int, ModelRevokeLease] = {
            le.lease_id: le for le in request.leases
        }
        probes_by_id: dict[int, ModelRevokeProbe] = {
            p.lease_id: p for p in request.probes
        }
        files_by_id: dict[int, ModelRevokeFiles] = {
            f.lease_id: f for f in request.files
        }

        # Build results lookup by lease_id
        results_by_lease: dict[int, list[dict[str, Any]]] = {}
        for r in request.results:
            lid = r.get("lease_id")
            if lid is not None:
                results_by_lease.setdefault(lid, []).append(r)

        revoked: set[int] = set()
        rows: list[ModelRevokeRow] = []
        worker_failure_rows: list[dict[str, Any]] = []
        push_failed_rows: list[dict[str, Any]] = []
        withheld_leases: set[int] = set()

        # Determine dead leases
        dead: set[int] = set()
        for le in request.leases:
            probe = probes_by_id.get(le.lease_id)
            if probe and not probe.group_alive and not probe.tagged_alive:
                dead.add(le.lease_id)

        def _dead_unrecorded() -> set[int]:
            return {
                lid
                for lid in dead
                if lid not in revoked and leases_by_id[lid].result_recorded_at is None
            }

        def _no_result_recorded(lid: int) -> bool:
            le = leases_by_id[lid]
            return le.result_recorded_at is None

        def _has_result(lid: int) -> bool:
            return lid in results_by_lease

        def _revoke(lid: int, cause: str) -> None:
            revoked.add(lid)
            rows.append(ModelRevokeRow(lease_id=lid, cause=cause))

        # ── Step 1: limit_exit ──
        for lid in sorted(_dead_unrecorded()):
            f = files_by_id.get(lid)
            if f and f.limit_exit:
                _revoke(lid, "limit_exit")

        # ── Step 2: push_failed ──
        for lid in sorted(dead):
            if lid in revoked:
                continue
            if not _no_result_recorded(lid):
                continue
            f = files_by_id.get(lid)
            if not f or f.push_failed is None:
                continue
            # Check for verified fix: result with kind fix_submitted whose head_sha != dispatch_head
            le = leases_by_id[lid]
            has_verified_fix = False
            for r in results_by_lease.get(lid, []):
                if (
                    r.get("kind") == "fix_submitted"
                    and r.get("head_sha") != le.dispatch_head
                ):
                    has_verified_fix = True
                    break
            if has_verified_fix:
                continue
            _revoke(lid, "push_failed")
            short = _short_key(le.pr)
            push_failed_rows.append(
                {
                    "lease_id": lid,
                    "pr": short,
                    "dispatch_head": le.dispatch_head,
                    "cause": "push_failed.json",
                    **f.push_failed,
                }
            )

        # ── Step 2b: fix_submitted whose PR is still at the dispatch head on GitHub ──
        for lid in sorted(leases_by_id):
            le = leases_by_id[lid]
            if lid in revoked or le.result_recorded_at is not None:
                continue
            short = _short_key(le.pr)
            for r in results_by_lease.get(lid, []):
                if r.get("kind") != "fix_submitted":
                    continue
                exact = request.exact_heads.get(short)
                if exact is None:
                    withheld_leases.add(lid)  # not read: judged next tick
                    continue
                if exact != le.dispatch_head or r.get("head_sha") == le.dispatch_head:
                    continue
                if lid in dead:
                    _revoke(lid, "push_failed")
                    push_failed_rows.append(
                        {
                            "lease_id": lid,
                            "pr": short,
                            "dispatch_head": le.dispatch_head,
                            "cause": "head_unchanged_on_remote",
                            "live_head": exact,
                            "attempted_head": str(r.get("head_sha") or ""),
                        }
                    )
                else:
                    withheld_leases.add(lid)

        # ── Step 3: judge_review ──
        for lid in sorted(leases_by_id):
            if lid in revoked:
                continue
            le = leases_by_id[lid]
            if le.result_recorded_at is not None:
                continue
            f = files_by_id.get(lid)
            if f and f.judge_review:
                _revoke(lid, "judge_review")
                withheld_leases.add(lid)

        # ── Step 4: out_of_scope ──
        for lid in sorted(leases_by_id):
            if lid in revoked:
                continue
            le = leases_by_id[lid]
            if le.result_recorded_at is not None:
                continue
            if _has_result(lid):
                continue
            short = _short_key(le.pr)
            repo = _repo_from_pr(le.pr)
            if repo in request.out_of_scope and short not in request.excused:
                _revoke(lid, "out_of_scope")
                withheld_leases.add(lid)

        # ── Step 5: no_attempt_result ──
        for lid in sorted(leases_by_id):
            if lid in revoked:
                continue
            le = leases_by_id[lid]
            if not _no_result_recorded(lid):
                continue
            if _deadline_passed(now, le.deadline_at):
                continue
            results_for_lease = results_by_lease.get(lid, [])
            for r in results_for_lease:
                rkind = r.get("kind", "")
                if rkind not in _NO_ATTEMPT_KINDS:
                    continue
                f = files_by_id.get(lid)
                result_file = f.result_file if f else None
                extra: dict[str, Any] = {}
                if result_file and isinstance(result_file, dict):
                    extra = {k: v for k, v in result_file.items() if k != "kind"}
                sub_kind = _classify_no_attempt(rkind, extra)
                if sub_kind is None:
                    continue
                # Skip cause leases unless sub_kind is in the allowed set
                if _is_cause(le.pr) and sub_kind not in _SKIP_CAUSE_UNLESS:
                    continue
                if lid in dead:
                    _revoke(lid, "no_attempt_result")
                    worker_failure_rows.append(
                        {
                            "ts": now,
                            "lease_id": lid,
                            "pr": le.pr,
                            "kind": "no_attempt_result",
                            "result_kind": sub_kind,
                            "head": le.dispatch_head,
                            "input": f.worker_input if f else "",
                        }
                    )
                else:
                    withheld_leases.add(lid)
                # Result removed either way
                break

        discarded = (
            revoked | withheld_leases
        )  # the controller drops these results from the node's input

        # ── Step 6: record no_result journal ──
        for lid in sorted(dead):
            le = leases_by_id[lid]
            if not _no_result_recorded(lid):
                continue
            f = files_by_id.get(lid)
            if f and f.push_failed is not None:
                continue  # push-back failures keep their separate evidence
            result_file = f.result_file if f else None
            if result_file is not None and (
                isinstance(result_file, dict)
                and result_file.get("kind", "no_result_file") != "no_result_file"
            ):
                continue
            if f and f.no_result_diagnostic:
                continue
            worker_failure_rows.append(
                {
                    "ts": now,
                    "lease_id": lid,
                    "pr": le.pr,
                    "kind": "no_result_file",
                    "head": le.dispatch_head,
                }
            )
            if lid not in revoked and not _deadline_passed(now, le.deadline_at):
                _revoke(lid, "no_result_file")

        # ── Step 7: no_result_exit ──
        for lid in sorted(_dead_unrecorded()):
            le = leases_by_id[lid]
            if _deadline_passed(now, le.deadline_at):
                continue
            f = files_by_id.get(lid)
            if f and f.valid_result:
                continue
            _revoke(lid, "no_result_exit")

        # ── Step 8: moved_head_timeout ──
        for lid in sorted(_dead_unrecorded()):
            le = leases_by_id[lid]
            if _is_cause(le.pr):
                continue
            if not _deadline_passed(now, le.deadline_at):
                continue
            if not _is_sha40(le.dispatch_head):
                continue
            f = files_by_id.get(lid)
            if f and f.valid_result:
                continue
            short = _short_key(le.pr)
            current = request.exact_heads.get(short) or request.snapshot_heads.get(
                short
            )
            if current and _is_sha40(current) and current != le.dispatch_head:
                _revoke(lid, "moved_head_timeout")

        # Write revoked ids in ascending order, to the writer the container provides
        revoked_sorted = sorted(revoked)
        if revoked_sorted:
            writer: ProtocolLeaseRevokeWriter = self._container.get_service(
                WRITER_PROTOCOL
            )
            for lid in revoked_sorted:
                writer.revoke(lid)

        # Build kept_results: results whose lease is not revoked and not withheld
        kept_results: list[dict[str, Any]] = []
        for r in request.results:
            lid = r.get("lease_id")
            if lid is not None and lid not in discarded:
                kept_results.append(r)

        return ModelRevokeResult(
            correlation_id=request.correlation_id,
            revoked_lease_ids=revoked_sorted,
            rows=rows,
            worker_failure_rows=worker_failure_rows,
            push_failed_rows=push_failed_rows,
            kept_results=kept_results,
        )
