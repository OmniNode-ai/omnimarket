# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why GitHub reads a head BLOCKED that the PR watcher reads GREEN (OMN-19998).

Absent. omnimarket#4138 at head 248f3402a610 (PR watcher state 2026-10-19T02:29:39Z): 73 check-runs, all completed and
none failed, so the rollup was SUCCESS, but ``CI Summary``, ``Customer Path Boundary (OMN-18012)``, ``JS Toolchain
Hermetic (OMN-18012)`` and ``Wire Compatibility Gate`` (required on omnimarket:dev) had no copy on the head: the PR's own
``ci.yml`` change kept those jobs from starting. The controller read the head green, update-branched it six times
(2026-10-18T22:52:35Z to 2026-10-19T01:25:37Z) and then gated it ``lab_unproven``, which the lab prover never takes
from a BLOCKED head, so no worker was sent. A required context with no copy on a head whose checks all finished at
least ``ABSENT_SETTLE_MINUTES`` ago is the PR's own red.

Cancelled. a private-repository PR (#833) at head 77270538baba: ``validate-plugin``, its one required context, was cancelled
at the 25-minute job limit and no run followed it, and an update-branch on a head already on its base tip changed
nothing. The controller reruns that job.

Unrequired. a private-repository PR (#975) at head 329341501c11 (PR watcher state 2026-10-22T09:45:06Z): ``omni-home-tests``, not
required on its private base (whose one required context ``ci`` was green), was cancelled with no run after it.
GitHub's rollup read FAILURE and its merge state UNSTABLE, which merges; the watcher read the head GREEN. The controller
read it red (``cancelled_producer``), its rerun at 2026-10-22T04:59:50Z failed, lease 14258 found nothing to fix, and
the head sat gated ``no_attempt:nothing_to_fix`` for over three hours. A cancelled copy of a context the base does not
require holds nothing: the controller reads such a head green.

Told. Lease 11239 (omnimarket#4138 at head 199f18b11de3, 2026-10-19T06:55:05Z) was sent for the absent contexts, but
its brief and its CI context named no red ("No check is red at this head"), so the worker wrote blocked
reason=nothing_to_fix and the head was gated with nothing to lift it. ``absent_context_section`` and
``absent_worker_rule`` are the words that tell a worker the absent contexts are its red.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Any

from omnimarket.nodes.node_pr_landing_escalation_plan_compute.models.model_landing_blocked_head import (
    ModelLandingBlockedHeadRequest,
    ModelLandingBlockedHeadResult,
)

ABSENT_SETTLE_MINUTES = 20  # a workflow can start minutes after the first ones finish
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _rows(ci: Mapping[str, Any]) -> list[Any]:
    return [r for r in ci.get("runs") or () if isinstance(r, (list, tuple))]


def green_at(ci: Mapping[str, Any], head: str) -> bool:
    """The watcher's record is at ``head`` and reads it GREEN, with no red and no pending check."""
    return (
        bool(head)
        and ci.get("sha") == head
        and not ci.get("red")
        and not ci.get("pending")
        and str(ci.get("verdict") or "GREEN").upper() == "GREEN"
    )


def settled_blocked(
    ci: Mapping[str, Any], head: str, merge_state: str, now: str
) -> bool:
    """A green record at ``head`` that GitHub reads BLOCKED, whose every check-run completed at least
    ``ABSENT_SETTLE_MINUTES`` before ``now``. An unread stamp is not settled."""
    rows = _rows(ci)
    if str(merge_state).upper() != "BLOCKED" or not green_at(ci, head) or not rows:
        return False
    if any(len(r) < 2 or str(r[1]) != "completed" for r in rows):
        return False
    try:
        at = datetime.strptime(now, STAMP)
        done = max(
            datetime.strptime(str(r[3]), STAMP) for r in rows if len(r) > 3 and r[3]
        )
    except ValueError:  # an unread stamp, or no row with one (max of nothing)
        return False
    return (at - done).total_seconds() >= ABSENT_SETTLE_MINUTES * 60


def absent_required(request: ModelLandingBlockedHeadRequest) -> tuple[str, ...]:
    ci, required = request.ci, request.required
    if required is None or not settled_blocked(
        ci, request.head, request.merge_state, request.now
    ):
        return ()
    present = {str(r[0]) for r in _rows(ci) if r}
    return tuple(sorted({str(n) for n in required} - present))


def cancelled_required(request: ModelLandingBlockedHeadRequest) -> tuple[str, ...]:
    """The job ids of the required contexts whose only copy at the head was cancelled with no run after it, from the
    record's ``cancelled`` names and ``detail`` (``[name, job id, started]``) rows. A check with any copy that is not a
    completed cancellation (a successor ran or runs) or with no job id is not named."""
    ci, required = request.ci, request.required
    if required is None or not green_at(ci, request.head):
        return ()
    req = {str(n) for n in required}
    jobs = {
        str(r[0]): str(r[1])
        for r in ci.get("detail") or ()
        if isinstance(r, (list, tuple)) and len(r) >= 2 and str(r[1]).isdigit()
    }
    out: list[str] = []
    for name in map(str, ci.get("cancelled") or ()):
        copies = [r for r in _rows(ci) if len(r) >= 3 and str(r[0]) == name]
        if name not in req or name not in jobs or not copies:
            continue
        if any(str(r[1]) != "completed" or str(r[2]) != "cancelled" for r in copies):
            continue
        if jobs[name] not in out:
            out.append(jobs[name])
    return tuple(out)


def cancelled_unrequired(request: ModelLandingBlockedHeadRequest) -> tuple[str, ...]:
    """The cancelled names at a green record that GitHub reads UNSTABLE (mergeable, a check that is not required
    failing), when no one of them is a required context and every copy of each is a completed cancellation. Any
    required cancelled name, a copy that ran or runs, an unread required set or another state names nothing."""
    ci, required = request.ci, request.required
    names = sorted({str(n) for n in ci.get("cancelled") or ()})
    if (
        required is None
        or str(request.merge_state).upper() != "UNSTABLE"
        or not names
        or not green_at(ci, request.head)
    ):
        return ()
    if set(names) & {str(n) for n in required}:
        return ()
    copies = [r for r in _rows(ci) if len(r) >= 3 and str(r[0]) in names]
    if {str(r[0]) for r in copies} != set(names) or any(
        str(r[1]) != "completed" or str(r[2]) != "cancelled" for r in copies
    ):
        return ()
    return tuple(names)


def cancelled_unrequired_of(
    repo: str,
    ci: Mapping[str, Any],
    live: Any,
    required_of: Callable[[str, str], Iterable[str] | None],
) -> list[str]:
    """``cancelled_unrequired`` for the controller's live read of a PR: ``required_of(repo, base)`` is read only for a
    head GitHub reads UNSTABLE with a FAILURE or ERROR rollup and the watcher names a cancelled check; unread names
    nothing."""
    state = str(getattr(live, "merge_state", "") or "")
    if (
        live is None
        or str(getattr(live, "rollup", "") or "").upper() not in ("FAILURE", "ERROR")
        or state.upper() != "UNSTABLE"
        or not ci.get("cancelled")
    ):
        return []
    required = required_of(repo, str(getattr(live, "base", "") or ""))
    req = None if required is None else tuple(map(str, required))
    return list(
        cancelled_unrequired(
            ModelLandingBlockedHeadRequest(
                ci, str(getattr(live, "head", "") or ""), req, state
            )
        )
    )


NOTHING_TO_FIX_KIND = "nothing_to_fix"
GREEN_READ: dict[str, Any] = {"ci": "green", "red_class": None, "red_checks": []}


def nothing_to_fix_green(
    facts: Mapping[str, Any],
    watcher_ci: Mapping[str, Any] | None,
    no_result: Mapping[str, Any] | None,
    worker_input: str,
) -> dict[str, Any]:
    """The facts a head reads when a worker judged it ``nothing_to_fix`` and the watcher reads it GREEN, else ``{}``.

    A worker that finds nothing red to fix has said the facts' red names nothing: ``red_checks`` is empty and every
    check-run the watcher read at the head finished green. Gating such a head ``no_attempt:nothing_to_fix`` holds a
    green, mergeable PR for as long as the head stays (a private-repository PR (#1763) green and CLEAN for 55 minutes at
    2026-11-09T08:31Z; omnibase_infra#5810 and #5817 the same night), the class a private-repository PR (#975) was in. Only
    that: a red the facts name (a failed check, an absent required context, a queue drop), a head that conflicts, a
    watcher record at another head or with a pending or red check, and a judgement at another head, input or kind
    leave the head as the facts read it. ``worker_input`` is the fingerprint the judgement was recorded against."""
    head = str(facts.get("head_sha") or "")
    if (
        str(facts.get("state") or "") != "open"
        or facts.get("ci") != "red"
        or facts.get("red_checks")
    ):
        return {}
    if facts.get("merge_state") == "conflicting" or not green_at(
        watcher_ci or {}, head
    ):
        return {}
    judged = no_result or {}
    held = (
        judged.get("head") == head
        and judged.get("kind") == NOTHING_TO_FIX_KIND
        and judged.get("input") == worker_input
    )
    return dict(GREEN_READ) if held else {}


def conflict_nothing_to_fix(
    no_result: Mapping[str, Any], facts: Mapping[str, Any]
) -> bool:
    """A conflict is always the worker's to resolve: a ``nothing_to_fix`` answer at a conflicting head did not look at
    the conflict and holds nothing (the per-head cap bounds the repeats)."""
    return (
        no_result.get("kind") == NOTHING_TO_FIX_KIND
        and facts.get("merge_state") == "conflicting"
    )


def ci_context_stale(ci: Mapping[str, Any], head: str) -> str:
    """Why a CI context read from the watcher record ``ci`` cannot be given a worker at ``head`` (OMN-26903), else "".

    ``ci_read_at_another_head``: the checks were read at another head, so the context says nothing is red (leases 57198 to
    57371 answered ``nothing_to_fix`` to it). ``ci_read_before_change``: the record was read before its last red check
    completed (``last_red_completed_at``), so it is older than the CI change that decided the dispatch. ISO stamps compare as text."""
    if str(ci.get("sha") or "") != head:
        return "ci_read_at_another_head"
    read_at, changed_at = (
        str(ci.get("read_at") or ""),
        str(ci.get("last_red_completed_at") or ""),
    )
    return (
        "ci_read_before_change"
        if read_at and changed_at and read_at < changed_at
        else ""
    )


ISO_STAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
)  # a run row's time cell; any other cell is no time


def reading_stale(ci: Mapping[str, Any], head: str) -> str:
    """Why the watcher record ``ci`` cannot decide a dispatch at ``head`` (OMN-27211), else "".

    ``ci_context_stale`` first, then ``ci_read_before_check_run``: the record was read before the newest check run of
    the head completed (the fourth cell of a completed run row; a queued or running run is the pending set's to judge), so a run it does not show may have changed the reds."""
    if why := ci_context_stale(ci, head):
        return why
    read_at = str(ci.get("read_at") or "")
    newest = max(
        (
            str(r[3])
            for r in ci.get("runs") or ()
            if isinstance(r, (list, tuple))
            and len(r) > 3
            and r[1] == "completed"
            and ISO_STAMP_RE.fullmatch(str(r[3]))
        ),
        default="",
    )
    return "ci_read_before_check_run" if read_at and newest and read_at < newest else ""


def ci_dispatch_wait(
    ci: Mapping[str, Any], head: str, required: Iterable[str] | None
) -> str:
    """Why a fix worker waits for CI at ``head`` (OMN-27211), else "": ``ci_stale:<why>`` or ``ci_pending:<names>``.

    On 2026-12-10 workers were sent to heads whose required checks were still running (``waiting_ci``, 17) or whose CI
    reading predated the head's newest check run (``ci_context_stale``, 24), and a second one followed on the same head
    (omnimarket#7598, #7600, #7604, #7595). A stale reading says nothing about what is pending, so it is judged first.
    ``required`` is the base's required contexts, ``None`` when unread: then any pending check waits."""
    if why := reading_stale(ci, head):
        return f"ci_stale:{why}"
    names = sorted(
        str(p)
        for p in ci.get("pending") or ()
        if required is None or str(p) in set(map(str, required))
    )
    return f"ci_pending:{','.join(names)}" if names else ""


def ci_wait_of(
    rec: dict[str, Any],
    facts: Mapping[str, Any],
    required: Iterable[str] | None,
    reread: Callable[[], Mapping[str, Any] | None],
    rereads: dict[str, str],
    short: str,
) -> str:
    """The wait reason that keeps a fix worker from a red head this tick (OMN-27211), else "".

    Only a red, non-conflicting head with a CI record is judged (a conflict worker reads no CI). A stale reading is read
    again first with ``reread`` (the watcher's state loaded anew), noted in ``rereads`` and replaced in ``rec`` when the
    fresh record is a different one; the dispatch is judged on the fresh record, never on the stale one. An unreadable
    re-read leaves the stale reading, which still holds the dispatch."""
    ci, head = rec.get("ci"), str(facts.get("head_sha") or "")
    if facts.get("ci") != "red" or facts.get("merge_state") == "conflicting" or not ci:
        return ""
    wait = ci_dispatch_wait(ci, head, required)
    if wait.startswith("ci_stale:"):
        rereads[short] = head
        try:
            fresh = reread()
        except (
            Exception
        ):  # an unreadable watcher keeps the reading held, never sends a worker on it
            fresh = None
        if fresh and fresh is not ci:
            rec["ci"] = fresh
            wait = ci_dispatch_wait(fresh, head, required)
    return wait


CI_CONTEXT_STALE_MARK = "# ci_context_stale: "
CI_CONTEXT_STALE_KIND = "ci_context_stale"  # the worker's ``blocked`` reason: no engine started on a context older than the CI change


def stale_lines(ci: Mapping[str, Any], head: str) -> list[str]:
    """The CI context's stale line for the watcher record ``ci`` at ``head``, else none (OMN-26903)."""
    why = ci_context_stale(ci, head)
    return [CI_CONTEXT_STALE_MARK + why] if why else []


def ci_context_stale_reason(text: str) -> str:
    """The reason a CI context text names for being stale, else ""."""
    return next(
        (
            ln[len(CI_CONTEXT_STALE_MARK) :].strip()
            for ln in text.splitlines()
            if ln.startswith(CI_CONTEXT_STALE_MARK)
        ),
        "",
    )


def write_stale_result(result_path: Any, why: str) -> None:
    """The blocked result of a worker whose engine never started on a stale CI context: the pool's fault, gating no PR."""
    result_path.write_text(
        json.dumps({"kind": "blocked", "reason": CI_CONTEXT_STALE_KIND, "detail": why})
        + "\n",
        encoding="utf-8",
    )


def stale_context_refused(
    brief: Mapping[str, Any], lease_dir: Any, result_path: Any, *, cause: bool = False
) -> bool:
    """Write the stale result and return True when the lease's ``ci-context.txt`` is stale: no worker is dispatched on it.

    A conflict worker reads no CI and a cause worker's context is its first member's, so neither is refused."""
    try:
        why = ci_context_stale_reason(
            (lease_dir / "ci-context.txt").read_text(encoding="utf-8")
        )
    except OSError:
        return False
    if (
        not why
        or cause
        or "conflict" in str((brief.get("brief") or {}).get("brief_class") or "")
    ):
        return False
    write_stale_result(result_path, why)
    return True


def judged_reds_of(
    lw: Any,
    state_dir: Any,
    lease_id: int,
    head: str,
    facts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The reds worker ``lease_id`` was shown at ``head`` (``judged_reds`` of its ``ci-context.txt``), ``{}`` when unreadable."""
    return judged_reds(
        (lw.worker_dir(state_dir, lease_id) / "ci-context.txt").read_text, head, facts
    )


def reds_cell(
    lw: Any,
    state_dir: Any,
    lease_id: int,
    head: str,
    kind: str = "",
    engine_rc: Any = None,
) -> dict[str, Any]:
    """``{"reds": [...]}`` for a failure row (the red set keys ``repeat_failure_parks``), else ``{}``; with ``defect`` for a
    ``nothing_to_fix`` answer given to a head with a red (OMN-27132)."""
    cell = {
        k: v
        for k, v in judged_reds_of(lw, state_dir, lease_id, head).items()
        if k == "reds"
    }
    return {
        **cell,
        **(
            {"defect": d} if (d := defect_of(kind, cell.get("reds"), engine_rc)) else {}
        ),
    }


def answer_entry(
    row: Mapping[str, Any],
    worker_input: str,
    judged: Mapping[str, Any],
    facts: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The gate memory of a no-attempt answer (``no_result_inputs``): head, input, kind and the reds it was shown (OMN-27132)."""
    return _held_entry(
        {
            "head": row["head"],
            "input": worker_input,
            "lease_id": row["lease_id"],
            "kind": row["result_kind"],
        },
        row["result_kind"],
        judged,
        facts,
    )


def no_result_entry(
    row: Mapping[str, Any],
    worker_input: str,
    judged: Mapping[str, Any],
    facts: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The gate memory of a worker that ended with no result file (``no_result_file``, OMN-27132).

    It has no ``kind`` (its gate stays ``no_result_file``); with a non-zero ``engine_rc`` and a red it was shown, it stands on
    head and reds alone like a no-attempt answer on a red head (``defect_of``)."""
    return _held_entry(
        {"head": row.get("head"), "input": worker_input, "lease_id": row["lease_id"]},
        NO_RESULT_KIND,
        judged,
        facts,
        engine_rc=row.get("engine_rc"),
    )


def _held_entry(
    entry: dict[str, Any],
    result_kind: str,
    judged: Mapping[str, Any],
    facts: Mapping[str, Any] | None,
    *,
    engine_rc: Any = None,
) -> dict[str, Any]:
    """``entry`` with the reds the worker was shown and, for a red head, its ``defect``.

    A worker whose context could not be read judges by the head's facts now when they are at the same head and the head does
    not conflict (a conflict worker reads no CI): their reds are what the worker was shown."""
    entry = {**entry, **judged}
    facts = facts or {}
    if (
        result_kind in RED_HEAD_DEFECTS
        and not entry.get("reds")
        and facts.get("head_sha") == entry["head"]
        and facts.get("merge_state") != "conflicting"
        and facts.get("red_checks")
    ):
        entry.update(reds=sorted(map(str, facts["red_checks"])), conflicting=False)
    if not entry.get("conflicting") and (
        defect := defect_of(result_kind, entry.get("reds"), engine_rc)
    ):
        entry["defect"] = defect
    return entry


WATCHER_LINE_RE = re.compile(
    r"^\S+#\d+ state=\S+ head=(?P<head>[0-9a-f]{40}) .*? ci=(?P<ci>[A-Z]+)\b(?:.*? red=(?P<red>.*?) pending=)?"
)
RED_SPLIT_RE = re.compile(
    r",(?! )"
)  # the watcher joins red names with a bare comma; a name may hold ", " itself


def judged_reds(
    context_of: Callable[[], str], head: str, facts: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The reds a no-attempt worker was shown, from its ``ci-context.txt`` (OMN-19998, ``no_attempt_stands``), and the head's
    conflict state when its result is read: ``{}`` when the context cannot be read or names another head, which leaves the
    gate on the input fingerprint alone. An unread head (``ci=UNREAD``, leases 57198 to 57371 on 2026-12-07: "nothing is red
    at this head yet") was shown no red, so ``reds`` is empty and the first read of its checks lifts the answer."""
    try:
        text = context_of()
    except OSError:
        return {}
    for line in text.splitlines():
        found = WATCHER_LINE_RE.match(line)
        if found is None or found.group("head") != head:
            continue
        red = found.group("red") if found.group("ci") != "UNREAD" else None
        reds = sorted(
            r.strip()
            for r in RED_SPLIT_RE.split(red or "")
            if r.strip() and r.strip() != "-"
        )
        return {
            "reds": reds,
            "conflicting": facts is not None
            and facts.get("merge_state") == "conflicting",
        }
    return {}


NOTHING_TO_FIX_ON_RED_DEFECT = "nothing_to_fix_on_red_head"
WAITING_CI_ON_RED_DEFECT = "waiting_ci_on_red_head"
NO_RESULT_ON_RED_DEFECT = "no_result_file_on_red_head"
WAITING_CI_KIND, NO_RESULT_KIND = "waiting_ci", "no_result_file"
RED_HEAD_DEFECTS = {
    NOTHING_TO_FIX_KIND: NOTHING_TO_FIX_ON_RED_DEFECT,
    WAITING_CI_KIND: WAITING_CI_ON_RED_DEFECT,
    NO_RESULT_KIND: NO_RESULT_ON_RED_DEFECT,
}


def defect_of(result_kind: str, reds: Any, engine_rc: Any = None) -> str:
    """The worker defect of an answer given to a head whose context named a red, else "" (OMN-27132).

    ``nothing_to_fix`` (omnimarket#6717 leases 59744 and 59750, #7548 leases 59758 and 59768), ``waiting_ci`` (the other
    no-attempt answer: omnimarket#7591 three times, #7268 and #7590 twice, 10:00Z to 11:00Z on 2026-12-10) and a
    ``no_result_file`` whose engine rc is non-zero (omnimarket#6752 twice at head 8ce4e4739c22 with one input digest) took
    two workers each at one head. A red the worker was shown is something to fix, so the answer is the worker's defect and
    no empty result: it holds the head on the head and its reds alone (``no_attempt_stands``), never on the worker-input
    fingerprint, which a base-tip move or a check-run row changes at an unchanged head. A new red, a red gone green or a
    conflict lifts it. A ``no_result_file`` with engine rc 0 or none read is no engine failure and has none."""
    if result_kind == NO_RESULT_KIND and not (
        isinstance(engine_rc, int)
        and not isinstance(engine_rc, bool)
        and engine_rc != 0
    ):
        return ""
    return RED_HEAD_DEFECTS.get(result_kind, "") if list(reds or ()) else ""


def no_attempt_stands(
    no_result: Mapping[str, Any], facts: Mapping[str, Any], fingerprint: str
) -> bool:
    """Whether a no-attempt answer (``nothing_to_fix``, ``waiting_ci``) still holds its head (OMN-19998, 2026-12-07).

    ``fingerprint`` is the head's worker input this tick (``landing_facts.worker_input_fingerprint``), a hash of every fact: a
    base-tip move named in a generic annotation, a check-run row or the passed-check list changed it at an unchanged head with
    unchanged reds, the gate lifted and an identical worker went out (a private-repository PR (#2251) at a560c4e5: input 2ff29010 at
    leases 57245 and 57269, 2de3f541 at 57305, then 57402). So the answer also stands while the reds named when it was read
    (``judged_reds``; none when the head was unread, as for leases 57198 to 57371) and the conflict state are the head's
    reds now: a red it did not judge, a red gone green, a first read of an unread head's checks or a conflict lifts it. An
    entry recorded without ``reds`` (an older sidecar, a missing result file) holds on the fingerprint alone, as before."""
    reds = no_result.get("reds")
    if no_result.get("defect") in RED_HEAD_DEFECTS.values() and isinstance(
        reds, list
    ):  # OMN-27132: head and checks alone
        return sorted(map(str, reds)) == sorted(
            map(str, facts.get("red_checks") or ())
        ) and bool(no_result.get("conflicting")) == (
            facts.get("merge_state") == "conflicting"
        )
    if no_result.get("input") == fingerprint:
        return True
    if not no_result.get("kind") or not isinstance(reds, list):
        return False
    return sorted(map(str, reds)) == sorted(
        map(str, facts.get("red_checks") or ())
    ) and bool(no_result.get("conflicting")) == (
        facts.get("merge_state") == "conflicting"
    )


RUN_FIELDS = ("name", "path", "event", "status", "conclusion", "id")


def absent_runs_argv(repo_full: str, head: str) -> list[str]:
    """The controller host's one read for an absent context: the workflow runs GitHub holds for ``head``."""
    return ["onex", "scm", "run-list", repo_full, "--head-sha", head]


NO_RED = "# No check is red at this head: there is no failing log to read."


def green_head_section(absent: Iterable[str] | None, read: Any = None) -> str:
    """The CI context's section for a head with no red check. With required contexts absent, ``read`` is the result of
    ``absent_runs_argv`` (``returncode``, ``stdout``, ``stderr``): one line per absent name, then one tab-separated
    line per workflow run at the head (a run that ended ``startup_failure`` has no check run), or why the runs could
    not be read. With none absent, or no read, the head has no failing log."""
    names = [str(n) for n in absent or ()]
    if not names or read is None:
        return NO_RED
    returncode, stdout, stderr = (
        read.returncode,
        str(read.stdout or ""),
        str(read.stderr or ""),
    )
    lines = [
        "# Required contexts with no check run at this head (OMN-19998): the base branch requires them, none of "
        "them reported, so GitHub reads the head BLOCKED. They are this PR's red:",
        *names,
    ]
    try:
        runs = json.loads(stdout).get("workflow_runs") if returncode == 0 else None
    except (ValueError, AttributeError):
        runs = None
    if not isinstance(runs, list):
        return "\n".join(
            [
                *lines,
                "# The workflow runs at this head could not be read: "
                + (stderr or stdout or "")[:300],
            ]
        )
    lines.append(
        "# Workflow runs at this head ("
        + ", ".join(RUN_FIELDS)
        + "), read by the controller host:"
    )
    lines += [
        "\t".join(str(r.get(k) or "") for k in RUN_FIELDS)
        for r in runs
        if isinstance(r, Mapping)
    ]
    if any(
        isinstance(r, Mapping) and r.get("conclusion") == "startup_failure"
        for r in runs
    ):
        lines.append(
            "# A workflow run that ended startup_failure has no check run: GitHub refused to start it."
        )
    return "\n".join(lines)


def absent_worker_rule(absent: Iterable[str] | None) -> str:
    """The worker prompt's paragraph for the absent contexts; empty for none."""
    names = [str(n) for n in absent or ()]
    if not names:
        return ""
    return (
        f"\nRequired contexts with no check run at this head: {', '.join(names)}. The base branch requires them "
        "and none of them reported, so GitHub reads the head BLOCKED however green its other checks are: they are "
        "this PR's red, and nothing_to_fix is not a result for them. The CI context file lists them with the "
        "workflow runs GitHub holds for the head. Find why the workflow that produces each never ran or never "
        "reported at this head (most often this PR's own change to that workflow: a workflow file GitHub refuses "
        "to start, a reusable-workflow call whose permissions, inputs or secrets it refuses, a job `if:`, a trigger "
        "or a path filter) and fix it in this PR. If the cause is outside this PR, write external_blocker naming "
        "it.\n"
    )


# OMN-24002: the stale_fleet facts of a red head. omnimarket's triage node (omnimarket#5931) classifies a head red only
# because the runners its jobs need are offline from two facts, each failing job's log and the labels of the runners the
# fleet reads online. The request model forbids extra keys, so the controller sends them only when the pinned nodes
# declare both fields and the class. The reads (an organisation runner list, one job log per red check) are made once a
# tick, only for a red head the watcher read at the same head, and an unread fleet means no job log is read at all.
STALE_FLEET_RED_FIELDS = frozenset({"failure_logs", "online_runner_labels"})
STALE_FLEET_CLASS = "stale_fleet"
STALE_FLEET_MAX_CHECKS = (
    8  # a head with more red checks than this is not read for job logs
)
_UNREAD: Any = object()


def stale_fleet_support(caps: Mapping[str, Any] | None) -> bool:
    """Whether the pinned nodes declare the stale_fleet seam: both request fields among the triage node's red-facts fields
    and the class among the decision node's red classes. Anything less is an older pin and the controller sends neither."""
    if not caps:
        return False
    return set(
        caps.get("red_facts_fields") or ()
    ) >= STALE_FLEET_RED_FIELDS and STALE_FLEET_CLASS in set(
        caps.get("red_classes") or ()
    )


def online_runner_labels(gh: Any, owner: str) -> list[list[str]] | None:
    """One label list per organisation runner the fleet reads online, or None when unread: a failed read, or an empty
    fleet (an empty read is not evidence of an offline fleet). The read is the facts source's own: its fixture world, or
    its ``online_runner_labels(owner)`` method; this node issues no GitHub call."""
    if callable(getattr(gh, "world", None)):
        fleet = gh.world().get("online_runner_labels")
    elif callable(getattr(gh, "online_runner_labels", None)):
        fleet = gh.online_runner_labels(owner)
    else:
        return None
    if not fleet:
        return None
    return [list(labels) for labels in fleet]


class FleetRead:
    """The stale_fleet seam of one tick: whether the pins declare it (``on``) and the fleet read once, whatever follows."""

    def __init__(self) -> None:
        self.on = False
        self._labels: Any = _UNREAD

    def labels(self, gh: Any, owner: str) -> list[list[str]] | None:
        if self._labels is _UNREAD:
            self._labels = online_runner_labels(gh, owner)
        labels: list[list[str]] | None = self._labels
        return labels


def fleet_facts(
    snap: Any, short: str, rec: Mapping[str, Any], live: Any
) -> dict[str, Any] | None:
    """``{"failure_logs": {check: log | None}, "online_runner_labels": [...]}`` for a red head, or None: the seam is not
    declared, the live head does not read red, the watcher did not read this head, no check is red or more than
    ``STALE_FLEET_MAX_CHECKS`` are, or the fleet is unread (no job log is read then). A red check with no job row in
    ``ci.detail`` has no log, which the classifier reads as not stale_fleet."""
    if (
        not snap.fleet.on
        or live is None
        or snap.lf.ci_of(str(getattr(live, "rollup", "") or "")) != "red"
    ):
        return None
    ci = rec.get("ci") or {}
    red = [str(n) for n in ci.get("red") or ()]
    if ci.get("sha") != live.head or not red or len(red) > STALE_FLEET_MAX_CHECKS:
        return None
    labels = snap.fleet.labels(snap.gh, snap.lf.OWNER)
    if not labels:
        return None
    jobs = {
        str(row[0]): str(row[1])
        for row in ci.get("detail") or ()
        if isinstance(row, (list, tuple)) and len(row) >= 2
    }
    return {
        "failure_logs": {
            n: (snap.gh.job_log_tail(short, jobs[n]) if n in jobs else None)
            for n in red
        },
        "online_runner_labels": labels,
    }


class FleetRules:
    """The red rules of one PR with its fleet facts added to the classifier's request, when there are any."""

    def __init__(
        self, rules: Any, facts_of: Callable[[], dict[str, Any] | None]
    ) -> None:
        self._rules, self._facts_of = rules, facts_of

    def classify_red(
        self, red: Iterable[str], runs: Iterable[Any], **kwargs: Any
    ) -> dict[str, Any]:
        result: dict[str, Any] = self._rules.classify_red(
            red, runs, **{**kwargs, **(self._facts_of() or {})}
        )
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._rules, name)


def fleet_rules(snap: Any, short: str, rec: Mapping[str, Any], live: Any) -> Any:
    """The rules ``build_pr_facts`` classifies with: the node's own, or wrapped to add the fleet facts of this red head."""
    return (
        FleetRules(snap.rules, lambda: fleet_facts(snap, short, rec, live))
        if snap.fleet.on
        else snap.rules
    )


class HandlerLandingBlockedHead:
    def handle(
        self, request: ModelLandingBlockedHeadRequest
    ) -> ModelLandingBlockedHeadResult:
        return ModelLandingBlockedHeadResult(
            absent=absent_required(request),
            cancelled=cancelled_required(request),
            unrequired=cancelled_unrequired(request),
        )


# Infra-transient reds (OMN-23868). A red whose every failed job died on the runner's own infrastructure (an image pull
# refused, a TLS or DNS failure) says nothing about the change: a worker sent to such a red finds nothing to fix. Every
# red name at the head, the ``CI Summary`` follower aside, must have a newest failed job whose log tail carries a pinned
# signature. The failed jobs are then rerun once per head through the stale-summary rerun path (the rerun counts as one
# of the stale-refresh memory's ``refreshes``), a newer failure at the same head with the same signature is one MSG
# naming the signature, and after that the head waits for a new head. An unread log, an unmatched tail, another
# signature or a failure no newer than the rerun's changes nothing (fail closed).
INFRA_SIGNATURES = (
    "error pulling image",
    "toomanyrequests",
    "TLS handshake timeout",
    "x509:",
    "connection reset by peer",
    "Temporary failure in name resolution",
    # OMN-19998 (2026-12-07): a self-hosted runner refusing the job at its free-disk floor before checkout ("has only
    # 4.86 GB free ... (below the 5 GB admission floor) ... This is an infra failure, not a domain defect"). Every red
    # of a private-repository PR (#1749) at heads aaa7891d and f0cab142 was this refusal; leases 57144, 57168, 57180 and 57371
    # each answered that only a rerun clears it, which a worker cannot do.
    "admission floor",
)
INFRA_MEMO = "infra_transient:"  # the sidecar's per-head step: ``infra_transient:<signature>@<newest failure time>``
INFRA_MSG_MEMO = "infra_transient_msg:"  # ``infra_transient_msg:<signature>``: the one MSG of the head
# the summary gate's log names no cause of its own; ``ci`` is the private repository's ("Every pytest shard passed", OMN-19998)
INFRA_FOLLOWER_NAMES = frozenset({"CI Summary", "ci"})
INFRA_LOG_TAIL = 200  # the log lines read for the signatures


def infra_signature_of(tail: str | None) -> str | None:
    """The first pinned signature in a job log tail (case-insensitive), or None."""
    low = (tail or "").lower()
    return next((sig for sig in INFRA_SIGNATURES if sig.lower() in low), None)


def infra_reds_of(
    ci: Mapping[str, Any], head: str
) -> tuple[dict[str, str], str] | None:
    """``({red name: newest failed job id}, newest failure time)`` of the watcher record at ``head``; None for another
    head or any red name with no job id or failure time."""
    if not head or ci.get("sha") != head:
        return None
    names = [str(n) for n in ci.get("red") or () if str(n) not in INFRA_FOLLOWER_NAMES]
    jobs = {
        r[0]: r[1]
        for r in ci.get("detail") or ()
        if isinstance(r, (list, tuple))
        and len(r) >= 2
        and isinstance(r[1], str)
        and r[1].isdigit()
    }
    times = {
        r[0]: r[3]
        for r in ci.get("red_facts") or ()
        if isinstance(r, (list, tuple))
        and len(r) == 4
        and isinstance(r[3], str)
        and r[3]
    }
    if not names or any(n not in jobs or n not in times for n in names):
        return None
    return {n: jobs[n] for n in names}, max(times[n] for n in names)


def infra_memo(signature: str, stamp: str) -> str:
    return f"{INFRA_MEMO}{signature}@{stamp}"


def infra_msg_memo(signature: str) -> str:
    return f"{INFRA_MSG_MEMO}{signature}"


def infra_told(mem: Mapping[str, Any] | None, head: str) -> str | None:
    """The signature the head's one MSG named, or None while none was written."""
    done = ((mem or {}).get("heads") or {}).get(head) or ()
    return next(
        (
            str(d)[len(INFRA_MSG_MEMO) :]
            for d in done
            if str(d).startswith(INFRA_MSG_MEMO)
        ),
        None,
    )


def infra_step(
    tails: Mapping[str, str | None],
    stamp: str,
    mem: Mapping[str, Any] | None,
    head: str,
) -> tuple[str, str, str] | None:
    """``(step, signature, stamp)``: ``rerun`` once, ``msg`` on a newer failure with the same signature after that
    rerun, ``wait`` once the MSG was written; None otherwise."""
    sigs = {infra_signature_of(t) for t in tails.values()}
    if not tails or None in sigs:
        return None
    sig = ",".join(sorted(s for s in sigs if s))
    if (said := infra_told(mem, head)) is not None:
        return "wait", said, ""
    done = [
        str(d)
        for d in (((mem or {}).get("heads") or {}).get(head) or ())
        if str(d).startswith(INFRA_MEMO)
    ]
    if not done:
        return "rerun", sig, stamp
    prior_sig, _, prior_stamp = done[-1][len(INFRA_MEMO) :].rpartition("@")
    return ("msg", sig, stamp) if prior_sig == sig and stamp > prior_stamp else None


def infra_plan(
    ci: Mapping[str, Any],
    head: str,
    mem: Mapping[str, Any] | None,
    read_tail: Callable[[str], str | None],
) -> tuple[str, str, str] | None:
    """The step of one red head: a head whose MSG was written reads no log; otherwise one tail is read per red name."""
    if (said := infra_told(mem, head)) is not None:
        return "wait", said, ""
    if (reds := infra_reds_of(ci, head)) is None:
        return None
    jobs, stamp = reds
    return infra_step(
        {name: read_tail(job) for name, job in sorted(jobs.items())}, stamp, mem, head
    )


# The words the landing tick posts and briefs (OMN-19998, OMN-23868): the head-cap escalation's worker briefs and result
# rules, its PR comments and ledger MSG rows, the retarget ask and the infra-transient MSG.
ESCALATION_PUSH_RULE = (
    "Push only with a plain fast-forward push, or with --force-with-lease=<ref>:<expected_old_head> naming the old "
    "head explicitly. Never push with a bare --force. Report every push in push_evidence, in order, as {ref, "
    "expected_old_head, new_head, mode}; the first expected_old_head is the head you were dispatched on or a head you "
    "last saw, and the last new_head is the head you report."
)
ESCALATION_RESULT_RULE = (
    "Write exactly one result file, with exactly one of: fix_submitted{head_sha} with push_evidence; "
    "close_superseded{head_sha, superseded_by}; external_blocker{blocker_kind, blocker_ref, person, reason} with "
    "blocker_kind one of operator_decision, production_gate, hold_row, collaborator, upstream_open. person is who must "
    "act (the PR author's login, operator, or the lane a hold names) and reason is one sentence naming the exact rule, "
    "check or decision that stops this head. Do not write the ledger and do not choose other work."
)
ESCALATION_CONFLICT = (
    "Escalation, conflict (OMN-19998). This PR's merge state is conflicting and the workers this head was given are "
    "spent. Merge origin/{base} into the PR branch in this worktree, resolve every conflict keeping the intent of both "
    "sides, run the focused tests of the files you resolved, commit the merge and push it as a fast-forward of the "
    "head you were dispatched on, then write fix_submitted. Never rebase and never force-push. When a conflict needs a "
    "choice only its author or the operator can make, write external_blocker naming that person and the choice."
)
ESCALATION_BASE_MERGE_RULE = (  # OMN-27903: a base merge makes a new head, which voids its Lab line
    "Merge the base only for a real conflict or for a red the base has repaired. When a failed check of this head "
    "reads success at the base tip and that success completed after this head's run of it failed, merge "
    "origin/{base} into the branch and push (fix_submitted). Otherwise never merge the base: it makes a new head, "
    "which voids the head's Lab line; rerun the failed jobs and keep the head.\n"
)
ESCALATION_TRIAGE = (
    "Escalation, triage (OMN-19998). The landing controller sent this head the workers its budget allows and none "
    "landed it; their results are below. Read them, the PR, its failing checks and its base, then end with exactly "
    "one verdict: fix_submitted (you found the fix and pushed it); close_superseded (the change is already on "
    "{base} or in a merged PR: name that PR in superseded_by, or omit it when the net diff is empty; the controller "
    "verifies it live before it closes anything); or external_blocker naming the person who must act and the exact "
    "rule, check or decision that stops this head (for operator_decision also rule_ref and rule_gap). The controller "
    "posts that person and reason on the PR once and sends no more workers to this head.\n"
    "A red check is base-inherited only when the same check name reads failure at the base tip now; a result that "
    "says another pull request fixes it is a claim to check against that pull request's state now, never a fact. "
    + ESCALATION_BASE_MERGE_RULE
    + "Results at this head:\n{prior}"
)
ESCALATION_DECIDE = (
    "Escalation, decide (OMN-19998; operator RULING 2026-10-16T03:24:42Z: no pull request waits on the operator or "
    "any person). The controller sent this head the workers its budget allows and a triage worker, and none landed "
    "it. The triage named what stops it: {blocker}\n"
    "Decide that yourself, within the standing rulings in the rolling work ledger, and act on it: fix the head and "
    "push it (fix_submitted); resolve a real conflict by merging origin/{base} into the branch (fix_submitted); rebind the head's "
    "evidence (its contract, receipt or binding) and push (fix_submitted); or close it when its change is already on "
    "{base} or in a merged PR (close_superseded, naming that PR). An operator_decision, hold_row or upstream_open "
    "blocker is yours to decide: never hold the PR for a person and never ask the operator. {collaborator}"
    "Only a true production or credential gate is reported: then write external_blocker with blocker_kind "
    "production_gate or credential_gate and the exact gate in reason; the controller reports it once to the "
    "orchestrator and the PR stays eligible for workers.\n"
    "A red check is base-inherited only when the same check name reads failure at the base tip now; a result that "
    "says another pull request fixes it is a claim to check against that pull request's state now, never a fact. "
    + ESCALATION_BASE_MERGE_RULE
    + "Results at this head:\n{prior}"
)
ESCALATION_DECIDE_COLLABORATOR = (
    "This is a collaborator's pull request (author {author}): the controller has told its author once, and the PR "
    "stays eligible for workers, so act on it as on any other. "
)
ESCALATION_DECIDE_RESULT_RULE = (
    "Write exactly one result file, with exactly one of: fix_submitted{head_sha} with push_evidence; "
    "close_superseded{head_sha, superseded_by}; external_blocker{blocker_kind, blocker_ref, reason} with blocker_kind "
    "production_gate or credential_gate only, and reason one sentence naming the exact gate; or, for a decided change "
    "in another repository this lease cannot push, blocker_kind other_repository, blocker_ref <owner/repo> and reason "
    "naming the change (the controller requests a lane for it). Do not write the ledger and do not choose other work."
)
AUTHOR_COMMENT = (
    "landing-controller (OMN-19998): @{author}, head `{head}` spent the workers the controller sends a head and an "
    "escalation triage worker without landing. The triage named: {reason}\n\n"
    "This pull request is not held. It stays eligible for the controller's workers, and a decision worker acts on it "
    "now; a push of yours to this branch is picked up on the next tick."
)
GATE_MSG = (
    "{now} | MSG | from=landing-controller | id={now}-landing-controller | to={to} | ticket=OMN-19998 | pr={pr} | "
    "head={head} | kind=gate | the landing controller's escalation met a production or credential gate on {pr} at "
    "head {short_head}: {reason}. The PR is not held: the controller keeps sending it workers (RULING "
    "2026-10-16T03:24:42Z)"
)
LANE_MSG = (  # OMN-19998: decided work in another repository, requested once per head
    "{now} | MSG | from=landing-controller | id={now}-landing-controller | to={to} | ticket=OMN-19998 | "
    "pr={pr} | head={head} | kind=lane | the landing controller's decision worker on {pr} at head {short_head} "
    "decided work in another repository that a worker leased on this PR cannot push: {reason}. Dispatch a lane for "
    "it. The PR is not held: the controller keeps sending it workers (RULING 2026-10-16T03:24:42Z)"
)
SUPERSEDED_CLOSE = (
    "landing-controller (OMN-19998): closing this pull request as superseded: {why}. Head `{head}` had spent its "
    "workers, and the controller verified live that its change is already on `{base}` before closing it."
)
RETARGET_ASK = (
    "landing-controller (OMN-19998): this pull request is based on `main`, but `{repo}` lands on `dev`, and `main` "
    "takes only promotion and hotfix branches. Please change its base to `dev` (for example `onex scm pr-edit {n} --base "
    "dev`) and update the branch. No fix worker is sent to it while it is based on `main`."
)
INFRA_TRANSIENT_MSG = (  # OMN-23868: a second identical infrastructure failure at one head
    "{now} | MSG | from=landing-controller | id={now}-landing-controller | to={to} | ticket=OMN-23868 | pr={pr} | "
    "head={head} | kind=infra_transient | the landing controller reran the failed jobs of {pr} at head {short_head} "
    "once and they failed again with the same runner-infrastructure signature: {signature}. No fix worker is sent to "
    "this head (the failure is not in the change); a new head, or the runner pool's owner, clears it"
)


NO_PRIOR_RESULTS = "- none found in the controller's last worker directories"
VOID_STATES = frozenset({"CLOSED", "MERGED"})
_REF_RE = re.compile(r"(?:[\w.-]+/)?([\w.-]+#\d+)")


def _ref_key(ref: Any) -> str:
    """``owner/repo#n`` and ``repo#n`` both read ``repo#n``; anything else reads as itself."""
    text = str(ref or "").strip()
    found = _REF_RE.fullmatch(text)
    return found.group(1) if found else text


def prior_results_text(
    rows: Iterable[Mapping[str, Any]], ref_states: Mapping[str, str]
) -> str:
    """The prior-results text of an escalation brief. A result whose ``blocker_ref`` reads CLOSED or MERGED in the
    watcher records (``ref_states``: ``repo#n`` to state) is void: it renders as one line saying so, so a later worker
    is not told to wait for a pull request that no longer exists (a decide brief replayed 'fixed by open #7968' for
    a pull request that had closed unmerged)."""
    states = {_ref_key(k): str(v).upper() for k, v in ref_states.items()}
    lines: list[str] = []
    for row in rows:
        ref = row.get("blocker_ref")
        state = states.get(_ref_key(ref)) if ref else None
        if state in VOID_STATES:
            lines.append(f"- blocker {ref} is {state}: this claim is void")
        else:
            lines.append(
                "- "
                + ", ".join(
                    f"{k} {' '.join(str(v).split())[:240]}" for k, v in row.items()
                )
            )
    return "\n".join(lines) or NO_PRIOR_RESULTS


CI_CONTEXT_TAIL, CI_CONTEXT_ERRORS, CI_CONTEXT_LINE_CHARS = 200, 20, 400
LOG_TS = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?")
STEP_START = re.compile(r"^##\[group\]Run ")


def failing_step_tail(
    log: str, lines: int = CI_CONTEXT_TAIL
) -> tuple[list[str], list[str], int]:
    """(the last ``lines`` lines of the failing step, the error lines, the log's line count).

    The failing step is the one holding the last ``##[error]`` line: the slice ends a few lines after it, before the
    next step's ``##[group]Run`` line (a post-job cleanup), and starts no earlier than its own. A log with no error
    line gives its last ``lines`` lines."""
    rows = [LOG_TS.sub("", ln)[:CI_CONTEXT_LINE_CHARS] for ln in log.splitlines()]
    errs = [i for i, ln in enumerate(rows) if "##[error]" in ln]
    if not errs:
        return rows[-lines:], [], len(rows)
    last = errs[-1]
    end = next(
        (
            i
            for i in range(last + 1, min(len(rows), last + 6))
            if STEP_START.match(rows[i])
        ),
        min(len(rows), last + 6),
    )
    step = next((i for i in range(last, -1, -1) if STEP_START.match(rows[i])), 0)
    start = max(step, end - lines)
    return rows[start:end], [rows[i] for i in errs[:CI_CONTEXT_ERRORS]], len(rows)
