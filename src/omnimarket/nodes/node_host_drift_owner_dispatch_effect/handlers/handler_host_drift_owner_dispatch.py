# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the host drift owner dispatch: an open drift item past its bound gets one owned fix lane (OMN-24239).

The host drift checker raised its escalations as journal lines and, with no dispatch command set, started
nothing: ``ledger-writer:bus`` stayed open 17.7 days and ``env-file:host-env`` 6.6 days with the journal
saying ``dispatched=no``. This pass reads the checker's open items, renders each as the FRICTION row the alarm
owner responder reads, asks the responder which causes need a lane (no live lane covers them, past the policy's
bound, not dispatched inside its window), writes a brief per cause and starts one lane per cause through the
injected runner. A placement that failed is a lane entry that says so and is not recorded, so the next pass
retries it. Every value is the overlay's; the ports are injected.

On a host the overlay enables, the pass also reads the fleet record: a required host whose heartbeat is stale or
was never received is one more open item, under one cause key per host (OMN-27878).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from omnimarket.models.model_alarm_owner_responder import (
    ModelAlarmOwnerRequest,
)
from omnimarket.models.model_stall_cause import ModelCauseDispatch
from omnimarket.nodes.node_alarm_owner_responder_compute.handlers.handler_alarm_owner_responder import (
    HandlerAlarmOwnerResponder,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.inmemory_adapters import (
    NullParkNotice,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelDriftLanePlaced,
    ModelDriftOpenItem,
    ModelDriftOwnerRequest,
    ModelDriftOwnerResult,
    ModelDriftParked,
    ModelLaneEnd,
    ModelSilentHost,
    ModelSilentHostRead,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.overlay import (
    ModelAlarmCells,
    ModelBriefSections,
    ModelDriftOwnerOverlay,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.protocols import (
    ProtocolBriefPreparer,
    ProtocolDispatchRecord,
    ProtocolDriftOpenItems,
    ProtocolLaneRunner,
    ProtocolLiveLanes,
    ProtocolParkNotice,
    ProtocolSilentHosts,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
#: The dispatch record keeps, beside a cause's stamp, the blocker text its last reopen answered under ``<cause>#blocker``.
BLOCKER_SUFFIX = "#blocker"
PARKED_SUFFIX = "#parked"
#: A reopen that started a lane stamps ``<cause>#reopened``; a second reopen inside the redispatch window is refused.
REOPENED_SUFFIX = "#reopened"
#: The lane the cause's stamp dispatched, and the stamps of the lanes it got inside the window (comma-joined).
LANE_SUFFIX = "#lane"
ATTEMPTS_SUFFIX = "#attempts"
#: When a never-received heartbeat was first read: the record holds no other stamp the owner bound can count from.
SILENT_SINCE_SUFFIX = "#silent-since"
SILENT_KEY = "host-silent"
SILENT_KIND = "silent-host"
_RECORD_SUFFIXES = (
    BLOCKER_SUFFIX,
    PARKED_SUFFIX,
    REOPENED_SUFFIX,
    LANE_SUFFIX,
    ATTEMPTS_SUFFIX,
    SILENT_SINCE_SUFFIX,
)
#: A recorded lane in one of these states is judged by its own rows, never by another stopped lane's blocker.
#: The empty outcome is a lane with no TERMINAL row.
_FOLLOWED_OUTCOMES = ("", "partial", "failed", "blocked")
_SUCCESSOR_OUTCOMES = ("partial", "failed")
#: The park notice reason of a reopen refused inside the window.
REOPEN_CAPPED_REASON = "blocker changed again inside the window"
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:T[\d:.]+Z?)?|\b\d{1,2}:\d{2}(?::\d{2})?Z?")
_SIZE = re.compile(r"\b\d+(?:\.\d+)?\s?(?:[KMGT]i?B|bytes?|ms|s|min|h)\b")
_BACKTICKED = re.compile(r"`([^`]+)`")
_UPPER_NAME = re.compile(r"\b[A-Z][A-Z_-]{2,}\b")
_CONSENT = "OPERATOR-CONSENT"


def blocker_names(text: str) -> tuple[str, ...]:
    """The sorted set of upper-case and backticked names of a blocker text, with uuids, times, sizes and digits removed."""
    for pattern in (_UUID, _TIME, _SIZE):
        text = pattern.sub(" ", text)
    text = re.sub(r"\d+", "", text)
    names = {_cell(n).strip("-_ ") for n in _BACKTICKED.findall(text)}
    names |= {n.strip("-_") for n in _UPPER_NAME.findall(text)}
    return tuple(sorted(n for n in names if n))


def blocker_fingerprint(cause: str, text: str) -> str:
    """The cause key and the names its blocker text carries; prose, times and request ids do not move it (OMN-27384)."""
    return f"{cause}|{','.join(blocker_names(text))}"


def _blocker_changed(cause: str, stored: str | None, text: str) -> bool:
    """True when the stored ``#blocker`` value does not answer ``text``.

    A value that already holds ``|`` is a fingerprint and is compared as written; a legacy prose value is fingerprinted
    first. Fingerprinting a fingerprint again drops its lower-case backticked names (OMN-27384).
    """
    if stored is None:
        return True
    kept = stored if "|" in stored else blocker_fingerprint(cause, stored)
    return kept != blocker_fingerprint(cause, text)


def _inside_window(stamp: str | None, now: str, window: timedelta) -> bool:
    if not stamp:
        return False
    try:
        then = datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)
        current = datetime.strptime(now, _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return False
    return current - then < window


def _recent_attempts(
    record: dict[str, str], cause: str, now: str, window: timedelta
) -> list[str]:
    stamps = record.get(f"{cause}{ATTEMPTS_SUFFIX}", "").split(",")
    return [stamp for stamp in stamps if _inside_window(stamp, now, window)]


def names_missing_consent(text: str) -> bool:
    return _CONSENT in text


def _cell(value: str, *, limit: int | None = None) -> str:
    """One ledger cell: no pipe, no line break, no run of spaces, cut at ``limit``."""
    text = " ".join(value.replace("|", " ").split())
    return text if limit is None else text[:limit]


def subject_of(item: ModelDriftOpenItem) -> str:
    return f"{item.host}:{item.key}"


def cause_key_of(item: ModelDriftOpenItem, alarm: ModelAlarmCells) -> str:
    """The key the responder dispatches on: the slugged condition and the subject (its own rule)."""
    return (
        f"{_NOT_SLUG.sub('-', alarm.condition.lower()).strip('-')}:{subject_of(item)}"
    )


def silent_item(
    silent: ModelSilentHost,
    alarm: ModelAlarmCells,
    record: dict[str, str],
    now: str,
) -> ModelDriftOpenItem:
    """The open item of one silent host, first seen when its heartbeat went stale or was first read as never sent."""
    item = ModelDriftOpenItem(
        host=silent.host,
        key=SILENT_KEY,
        kind=SILENT_KIND,
        declared=f"a heartbeat within {silent.stale_after_seconds}s on role {silent.role}",
        observed=(
            f"heartbeat last received {silent.last_heartbeat_at}"
            if silent.last_heartbeat_at
            else "heartbeat never received"
        ),
        first_seen_at=now,
        bound_seconds=silent.stale_after_seconds,
        verdict="DRIFT",
    )
    if silent.last_heartbeat_at:
        last = datetime.strptime(silent.last_heartbeat_at, _STAMP)
        first = (last + timedelta(seconds=silent.stale_after_seconds)).strftime(_STAMP)
    else:
        first = record.get(f"{cause_key_of(item, alarm)}{SILENT_SINCE_SUFFIX}", now)
    return item.model_copy(update={"first_seen_at": first})


def render_drift_row(item: ModelDriftOpenItem, alarm: ModelAlarmCells) -> str:
    """One FRICTION row for an open drift item, stamped with the moment the item was first seen.

    The cell grammar is the lab alarm's (``render_ledger_row`` of node_lab_alarm_deliver_effect): the alarm
    owner responder reads the stamp, ``actor``, ``condition``, ``subject`` and ``existing`` cells.
    """
    cells = [
        item.first_seen_at,
        "FRICTION",
        f"lane={alarm.lane}",
        f"actor={alarm.actor}",
        "model=none",
        f"class={alarm.friction_class}",
        f"condition={_cell(alarm.condition)}",
        f"subject={_cell(subject_of(item))}",
        f"raised_at={item.first_seen_at}",
        f"existing={alarm.ticket}",
        f"detail={_cell(item.kind)}",
        f"evidence={_cell(item.observed, limit=alarm.evidence_limit)}",
        f"host drift item {_cell(item.key)} open on {_cell(item.host)} since {item.first_seen_at}",
    ]
    return " | ".join(cells)


def render_brief(
    item: ModelDriftOpenItem,
    cause_key: str,
    lane: str,
    now: str,
    sections: ModelBriefSections,
    previous: ModelLaneEnd | None = None,
    *,
    ticket: str,
) -> str:
    """The task part of a fix lane's brief: the cause, the host, the item, what the checker read and the overlay's lines.

    The brief preparer completes it into the whole brief (rules block, ticket text, 3a) and checks it.
    """
    return (
        "Host drift: an open item past its owner bound\n\n"
        f"Cause key: {cause_key}\n"
        f"Lane: {lane}\n"
        f"Host: {item.host}\n"
        f"Item: {item.key} ({item.kind})\n"
        f"Verdict: {item.verdict}\n"
        f"Declared: {item.declared}\n"
        f"Observed: {item.observed}\n"
        f"First seen: {item.first_seen_at}; read at {now}\n\n"
        f"{_previous_lane(previous)}"
        f"{_criterion_steps(ticket, cause_key, lane)}"
        "Find why the item drifted and fix the cause through a pull request in the repository that owns the "
        "declaration or the installer, then show the host drift check clear the item on that host. Cite "
        f"cause={cause_key} in your CLAIM. A cause that lives only on that host (uncommitted work, a login) is "
        "reported in your final message with the observed text as evidence, never worked around.\n\n"
        f"{sections.exemplars}\n{sections.seams}\n{sections.runtime}\n{sections.delegation}\n"
    )


def _criterion_steps(ticket: str, cause_key: str, lane: str) -> str:
    """The brief's steps naming the one criterion the lane proves; without it the hand-off refuses the fix (AC36)."""
    return (
        "Before your first code change, name the one criterion this fix proves; the hand-off refuses a fix "
        "without it.\n"
        f"1. Look for a criterion of {ticket} that names the cause key {cause_key}. When there is none, append one "
        f"with `onex ticket append-criteria {ticket} --label AC<n> --line-file <file> --lane {lane}`, <n> being the "
        "next free AC number. Its line states the observed item and a falsifier that is a test command. Never "
        "rewrite another criterion.\n"
        "2. Put proves: AC<n> in your CLAIM.\n"
        f"3. In contracts/{ticket}.yaml list AC<n> under the requirements' acceptance, set `delivers:` to exactly "
        "[AC<n>], and add two dod_evidence items. First, a hosted `test_passes` item with binds_ac: [AC<n>] that "
        "runs the falsifier. Second, an item whose id contains `integration-proof` and names AC<n>, with "
        "execution_scope: local_done_gate and no binds_ac (the binding check refuses one there). Its evidence is "
        "the drift check clearing the item on the host, as an `onex` command or an asserted read of the live "
        "check. When that needs a lab rollout, say so and wait; never report the item cleared before the check "
        "reads it clear.\n\n"
    )


def _previous_lane(previous: ModelLaneEnd | None) -> str:
    """The brief's lines on the lane this one follows; empty for a first dispatch."""
    if previous is None:
        return ""
    if not previous.outcome:
        return f"Previous owner lane: {previous.lane} wrote no CLAIM, so it never started.\n\n"
    return (
        f"Previous owner lane: {previous.lane} ended {previous.outcome} and the item is still open. Start from what "
        f"it left. Its TERMINAL row:\n> {previous.terminal[:2000]}\n\n"
    )


class HandlerHostDriftOwnerDispatch:
    """``handle(request) -> result`` over the injected items, live lanes, dispatch record, briefs and runner."""

    def __init__(
        self,
        *,
        overlay: ModelDriftOwnerOverlay,
        items: ProtocolDriftOpenItems,
        live: ProtocolLiveLanes,
        record: ProtocolDispatchRecord,
        briefs: ProtocolBriefPreparer,
        runner: ProtocolLaneRunner,
        runner_path: str,
        claude_dir: str,
        clock: Callable[[], datetime],
        silent: ProtocolSilentHosts,
        notices: ProtocolParkNotice | None = None,
    ) -> None:
        self._silent = silent
        self._notices: ProtocolParkNotice = notices or NullParkNotice()
        self._overlay = overlay
        self._items = items
        self._live = live
        self._record = record
        self._briefs = briefs
        self._runner = runner
        self._runner_path = runner_path
        self._claude_dir = claude_dir
        self._clock = clock

    def handle(self, request: ModelDriftOwnerRequest) -> ModelDriftOwnerResult:
        overlay = self._overlay
        began = self._clock()
        now = began.astimezone(UTC).strftime(_STAMP)
        state = self._items.read()
        recorded_all = self._record.load()
        settings = overlay.silent_hosts
        silence = ModelSilentHostRead()
        judged = settings is not None and state.host in settings.enabled_hosts
        if judged:
            silence = self._silent.read(state.host, began)
        silent_items = tuple(
            silent_item(host, overlay.alarm, recorded_all, now)
            for host in silence.silent
        )
        read = (*state.items, *silent_items)
        excluded_kinds = frozenset(overlay.excluded_kinds)
        excluded_keys = frozenset(overlay.excluded_keys)
        kept = tuple(
            item
            for item in read
            if item.kind not in excluded_kinds and item.key not in excluded_keys
        )
        by_cause = {cause_key_of(item, overlay.alarm): item for item in kept}
        window = timedelta(hours=overlay.policy.redispatch_after_hours)
        follow = overlay.lane_follow_up
        # Only a lane whose stamp is inside the window is read: past it the responder dispatches the cause anyway.
        recorded_lanes = (
            {
                cause: recorded_all[f"{cause}{LANE_SUFFIX}"]
                for cause in by_cause
                if f"{cause}{LANE_SUFFIX}" in recorded_all
                and _inside_window(recorded_all.get(cause), now, window)
            }
            if follow
            else {}
        )
        live = self._live.read(tuple(by_cause), recorded_lanes)
        followed = {
            cause: end
            for cause, end in live.lane_ends.items()
            if end.outcome in _FOLLOWED_OUTCOMES
        }
        successors = {
            cause: end
            for cause, end in followed.items()
            if end.outcome in _SUCCESSOR_OUTCOMES
            or (
                follow is not None
                and not end.claimed
                and not _inside_window(
                    recorded_all[cause],
                    now,
                    timedelta(seconds=follow.claim_bound_seconds),
                )
            )
        }
        full = frozenset(
            cause
            for cause in by_cause
            if follow is not None
            and len(_recent_attempts(recorded_all, cause, now, window))
            >= follow.max_lanes_per_window
        )
        successors = {c: end for c, end in successors.items() if c not in full}
        # A stopped fix episode whose blocker text the record has not answered is reopened (OMN-27384): its
        # dispatch stamp is withheld from the responder, so the window no longer holds it back. A live covering
        # lane still does.
        # The record keeps a fingerprint, never prose: free text carries times and a request uuid that never
        # repeat, so a prose compare reopened one blocked item every 30 to 45 minutes. A record written as prose
        # by an earlier pass is fingerprinted on read.
        parked = frozenset(
            cause
            for cause, text in live.stopped_blockers.items()
            if text and names_missing_consent(text) and cause not in successors
        )
        changed = frozenset(
            cause
            for cause, text in live.stopped_blockers.items()
            if text
            and cause not in parked
            and cause not in followed
            and _blocker_changed(
                cause, recorded_all.get(f"{cause}{BLOCKER_SUFFIX}"), text
            )
        )
        # A cause that reopened inside the window keeps its dispatch stamp: at most one reopen per window. The cap
        # holds while the cause's stamp is still the one its reopen wrote (a stamp older than the reopen's is a record
        # someone reset by hand).
        capped = frozenset(
            cause
            for cause in changed
            if _inside_window(
                recorded_all.get(f"{cause}{REOPENED_SUFFIX}"), now, window
            )
            and recorded_all.get(cause, "") >= recorded_all[f"{cause}{REOPENED_SUFFIX}"]
        )
        reopened = changed - capped
        notices: list[ModelDriftParked] = []
        recorded_parked = dict(recorded_all)
        for cause in sorted(parked):
            text = live.stopped_blockers[cause]
            fingerprint = blocker_fingerprint(cause, text)
            if recorded_all.get(f"{cause}{PARKED_SUFFIX}") == fingerprint:
                continue
            names = blocker_names(text)
            notices.append(ModelDriftParked(cause_key=cause, names=names))
            if not request.dry_run:
                self._notices.send(cause, names)
                recorded_parked[f"{cause}{PARKED_SUFFIX}"] = fingerprint
        for cause in sorted(capped):
            marker = f"capped|{recorded_all[f'{cause}{REOPENED_SUFFIX}']}"
            if recorded_all.get(f"{cause}{PARKED_SUFFIX}") == marker:
                continue
            names = blocker_names(live.stopped_blockers[cause])
            notices.append(ModelDriftParked(cause_key=cause, names=names))
            if not request.dry_run:
                self._notices.send(cause, names, REOPEN_CAPPED_REASON)
                recorded_parked[f"{cause}{PARKED_SUFFIX}"] = marker
        # A blocked lane gets no successor inside the window: one message names its blocker cell.
        for cause, end in sorted(followed.items()):
            marker = f"lane-blocked|{end.lane}"
            if (
                end.outcome != "blocked"
                or cause in parked
                or recorded_all.get(f"{cause}{PARKED_SUFFIX}") == marker
            ):
                continue
            names = blocker_names(end.blocker)
            notices.append(ModelDriftParked(cause_key=cause, names=names))
            if not request.dry_run:
                said = (
                    f"blocker={end.blocker}"
                    if end.blocker
                    else "it has no blocker= cell"
                )
                self._notices.send(
                    cause, names, f"lane {end.lane} ended blocked, {said}"
                )
                recorded_parked[f"{cause}{PARKED_SUFFIX}"] = marker
        dispatched = {
            cause: stamp
            for cause, stamp in recorded_all.items()
            if not cause.endswith(_RECORD_SUFFIXES)
            and cause not in reopened
            and cause not in successors
        }
        # A parked cause waits for the consent, never for a lane: it keeps (or is given) a stamp inside the window.
        for cause in parked:
            dispatched.setdefault(cause, now)
        # A cause that had its lanes for this window gets no further one, whatever withheld its stamp.
        for cause in full:
            dispatched[cause] = now
        answer = HandlerAlarmOwnerResponder().handle(
            ModelAlarmOwnerRequest(
                rows=tuple(render_drift_row(item, overlay.alarm) for item in kept),
                now=now,
                policy=overlay.policy,
                dispatched=dispatched,
                # A cause whose lane read timed out is held back, never dispatched blind: a second lane for a cause
                # that may have one running is the worse miss (OMN-27916).
                covered_causes=(*live.covered_causes, *live.unread_causes),
                covered_lanes=live.covered_lanes,
            )
        )
        lanes: list[ModelDriftLanePlaced] = []
        recorded = recorded_parked
        # A read that judged nothing keeps the silence stamps it cannot confirm.
        stamps_changed = False
        if judged and not silence.unread:
            never = {
                f"{cause_key_of(item, overlay.alarm)}{SILENT_SINCE_SUFFIX}": item.first_seen_at
                for item, host in zip(silent_items, silence.silent, strict=True)
                if not host.last_heartbeat_at
            }
            kept_stamps = {
                key: value
                for key, value in recorded.items()
                if key.endswith(SILENT_SINCE_SUFFIX)
            }
            stamps_changed = kept_stamps != never
            for key in kept_stamps.keys() - never.keys():
                del recorded[key]
            recorded.update(never)
        for dispatch in answer.dispatches:
            item = by_cause[dispatch.cause_key]
            left = overlay.pass_budget_seconds - (self._clock() - began).total_seconds()
            if left <= 0:
                lanes.append(self._deferred(dispatch, request, ""))
                continue
            prepared = self._briefs.prepare(
                lane=dispatch.lane,
                name=f"{dispatch.lane}-brief.md",
                text=render_brief(
                    item,
                    dispatch.cause_key,
                    dispatch.lane,
                    now,
                    overlay.brief.sections,
                    successors.get(dispatch.cause_key),
                    ticket=overlay.dispatch.ticket,
                ),
                budget_seconds=left,
            )
            argv = self._argv(prepared.path, dispatch.lane, dispatch.cause_key)
            if prepared.deferred:
                lanes.append(self._deferred(dispatch, request, prepared.path))
                continue
            if not prepared.passed:
                lanes.append(
                    ModelDriftLanePlaced(
                        cause_key=dispatch.cause_key,
                        lane=dispatch.lane,
                        argv=argv,
                        brief_path=prepared.path,
                        brief_checked=False,
                        brief_sha256=prepared.sha256,
                        started=False,
                        dry_run=request.dry_run,
                        detail=f"brief-check-refused: {prepared.detail}",
                    )
                )
                continue
            if request.dry_run:
                lanes.append(
                    ModelDriftLanePlaced(
                        cause_key=dispatch.cause_key,
                        lane=dispatch.lane,
                        argv=argv,
                        brief_path=prepared.path,
                        brief_checked=True,
                        brief_sha256=prepared.sha256,
                        started=False,
                        dry_run=True,
                        detail="dry run: brief check passed, no lane started",
                    )
                )
                continue
            outcome = self._runner.place(argv)
            if outcome.started:
                recorded[dispatch.cause_key] = now
                recorded[f"{dispatch.cause_key}{LANE_SUFFIX}"] = dispatch.lane
                recorded[f"{dispatch.cause_key}{ATTEMPTS_SUFFIX}"] = ",".join(
                    [
                        *_recent_attempts(
                            recorded_all, dispatch.cause_key, now, window
                        ),
                        now,
                    ]
                )
                if dispatch.cause_key in reopened:
                    recorded[f"{dispatch.cause_key}{REOPENED_SUFFIX}"] = now
                    recorded[f"{dispatch.cause_key}{BLOCKER_SUFFIX}"] = (
                        blocker_fingerprint(
                            dispatch.cause_key,
                            live.stopped_blockers[dispatch.cause_key],
                        )
                    )
            lanes.append(
                ModelDriftLanePlaced(
                    cause_key=dispatch.cause_key,
                    lane=dispatch.lane,
                    argv=argv,
                    brief_path=prepared.path,
                    brief_checked=True,
                    brief_sha256=prepared.sha256,
                    started=outcome.started,
                    dry_run=False,
                    detail=outcome.detail,
                )
            )
            if outcome.started and not request.dry_run:
                # A started lane is recorded the moment it starts: a pass the unit ends later in this loop must not
                # lose it, or the next pass dispatches the cause again (OMN-24239).
                self._record.save(recorded)
        if not request.dry_run and (
            any(lane.started for lane in lanes) or notices or stamps_changed
        ):
            self._record.save(recorded)
        return ModelDriftOwnerResult(
            host=state.host,
            items_read=len(read),
            rows_rendered=len(kept),
            lanes=tuple(lanes),
            skipped=answer.skipped,
            refusals=answer.refusals,
            parked=tuple(notices),
            silent_unread=silence.unread,
        )

    def _deferred(
        self,
        dispatch: ModelCauseDispatch,
        request: ModelDriftOwnerRequest,
        brief_path: str,
    ) -> ModelDriftLanePlaced:
        """A lane the pass ran out of time for: not refused, not recorded, placed by the next pass."""
        return ModelDriftLanePlaced(
            cause_key=dispatch.cause_key,
            lane=dispatch.lane,
            argv=self._argv(brief_path, dispatch.lane, dispatch.cause_key),
            brief_path=brief_path,
            brief_checked=False,
            brief_sha256="",
            started=False,
            dry_run=request.dry_run,
            deferred=True,
            detail=(
                f"deferred: the pass budget of {self._overlay.pass_budget_seconds:g} s ended before this brief "
                "was checked; the next pass places it"
            ),
        )

    def _argv(self, brief_path: str, lane: str, cause_key: str) -> tuple[str, ...]:
        dispatch = self._overlay.dispatch
        return (
            dispatch.interpreter,
            self._runner_path,
            dispatch.subcommand,
            "--brief",
            brief_path,
            "--lane",
            lane,
            "--model",
            dispatch.model,
            "--ticket",
            dispatch.ticket,
            "--cause",
            cause_key,
            *(("--claude-dir", self._claude_dir) if self._claude_dir else ()),
            *(arg for plugin in dispatch.plugins for arg in ("--plugin", plugin)),
            *dispatch.extra_args,
        )


__all__ = [
    "ATTEMPTS_SUFFIX",
    "BLOCKER_SUFFIX",
    "LANE_SUFFIX",
    "PARKED_SUFFIX",
    "REOPENED_SUFFIX",
    "REOPEN_CAPPED_REASON",
    "SILENT_KEY",
    "SILENT_KIND",
    "SILENT_SINCE_SUFFIX",
    "HandlerHostDriftOwnerDispatch",
    "blocker_fingerprint",
    "blocker_names",
    "cause_key_of",
    "render_brief",
    "render_drift_row",
    "silent_item",
    "subject_of",
]
