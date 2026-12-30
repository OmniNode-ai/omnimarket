# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab alarm's delivery: one post to the alert channel and one ledger row per episode (OMN-23906).

Edge-triggered, as scripts/lab_alarm.py is: a subject is delivered when it ENTERS the alarm state, and again
only when the overlay declares a repeat interval and the subject still reads ALARM that long after its last post
(OMN-28290): the repeat is posted and routed to the owner, names how long the episode has been open, and appends
no FRICTION row. An INDETERMINATE read neither clears nor starts an episode ("I could not
tell" is not "it recovered"). The channel step is once per episode: a subject is marked active only after a
delivered post, so a failed post is a typed failure of the run and is posted again on the next request; a failed
repeat is retried the same way. The
ledger step is retried on every later request until the row lands, and a subject that clears and re-raises
inside the overlay's window appends no second row. A condition the overlay routes to an owner also gets, once
per episode under the same window, one push notice on the alert channel and one MSG row addressed to the owner
lane, retried the same way. A condition the contract lists under ``responder_owners`` gets that row whether or
not the overlay routes it: its owner is the alarm owner responder's lane, named in the alarm's own text
(OMN-28302). A ``once_per_window`` condition gets that row only once its episode is ``owner_required_after_hours``
old, on any ALARM tick whatever became of the post, and once per redispatch window (OMN-26322). A request that
does not write delivers nothing and keeps nothing.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import yaml
from pydantic import ValidationError

from omnimarket.handlers.alarm_owner_ask import (
    NO_ALARM_OWNERS,
    AlarmOwners,
    still_open,
)
from omnimarket.handlers.bus_binding.outbox import CLASH_MARK
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelAlarmDelivery,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelDeliveryOverlay,
    ModelFallbackRoute,
    ModelLedgerSettings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.placement_outage import (
    PlacementOutageEpisodes,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    LedgerAppendError,
    LedgerReadError,
    ProtocolAlarmChannel,
    ProtocolAlarmLedger,
    ProtocolAlarmLedgerReader,
    ProtocolDeliveryStateStore,
)

CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"

_ACTIVE = "active"
_LAST_ROW = "ledger_last_row"
_PENDING = "ledger_pending"
_OWNER_PENDING = "owner_pending"
_OWNER_LAST = "owner_last"
_OWNER_OPEN = "owner_open"
_OWNER_DISPATCHED = "owner_dispatched"
_FALLBACK_PENDING = "fallback_pending"
_FALLBACK_LAST = "fallback_last"
_REPEATED = "repeated"
_OCCURRENCES = "occurrences"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_FAILURE_LIMIT = 300
_ROW_BREAKERS = re.compile(r"\s+")


def load_topics(path: Path = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _cell(value: str, *, limit: int | None = None) -> str:
    """One cell's text: no pipe, no newline, so it cannot become another cell."""
    flattened = _ROW_BREAKERS.sub(" ", value.replace("|", "/")).strip()
    if limit is not None and len(flattened) > limit:
        return flattened[: limit - 1] + "…"
    return flattened


def render_ledger_row(
    *,
    condition: str,
    subject: str,
    detail: str,
    evidence: str,
    stamp: datetime,
    raised_at: str,
    request_id: str,
    settings: ModelLedgerSettings,
) -> str:
    """One FRICTION row naming the condition, the subject and the evidence the condition read."""
    cells = [
        stamp.astimezone(UTC).strftime(_STAMP),
        "FRICTION",
        f"lane={settings.lane}",
        f"actor={settings.actor}",
        "model=none",
        f"class={settings.friction_class}",
        f"condition={_cell(condition)}",
        f"subject={_cell(subject)}",
        f"raised_at={raised_at}",
        f"existing={settings.ticket}",
        f"cost={_cell(settings.cost)}",
        f"detail={_cell(detail)}",
        f"evidence={_cell(evidence, limit=settings.evidence_limit)}",
        f"req={request_id}",
        f"lab alarm raised {_cell(condition)} on {_cell(subject)}; "
        "the detail and evidence cells carry what it read",
    ]
    return " | ".join(cells)


def render_owner_row(
    *,
    to_lane: str,
    ticket: str,
    lane: str,
    text: str,
    stamp: datetime,
    request_id: str,
) -> str:
    """One MSG row addressed to the route's owner lane, carrying the route's ticket and the request id."""
    stamped = stamp.astimezone(UTC).strftime(_STAMP)
    from_lane = _cell(lane)
    ident = f"{stamped}-{from_lane}"
    cells = [
        stamped,
        "MSG",
        f"from={from_lane}",
        f"to={_cell(to_lane)}",
        f"id={_cell(ident)}",
        f"ticket={_cell(ticket)}",
        f"req={_cell(request_id)}",
        _cell(text),
    ]
    return " | ".join(cells)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_STAMP)


def _parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)


class HandlerLabAlarmDeliver:
    """Deliver the alarms one condition read, over the injected channel, ledger and episode state."""

    def __init__(
        self,
        *,
        overlay: ModelDeliveryOverlay,
        channel: ProtocolAlarmChannel,
        ledger: ProtocolAlarmLedger,
        state: ProtocolDeliveryStateStore,
        clock: Callable[[], datetime],
        ledger_reader: ProtocolAlarmLedgerReader | None = None,
        placement_outage: PlacementOutageEpisodes | None = None,
        repeats: Callable[[str], bool] = lambda _condition: True,
        owners: AlarmOwners = NO_ALARM_OWNERS,
    ) -> None:
        self._owners = owners
        # Which conditions an open episode may repeat for; a caller that holds or drops a condition's posts
        # says no for it.
        self._repeats = repeats
        self._overlay = overlay
        self._placement_outage = placement_outage
        # The ledger is the episode memory of last resort: a FRICTION row of the same class, condition and
        # subject inside the dedupe window is never appended again, whatever the state store holds.
        self._ledger_reader = ledger_reader
        # One request at a time per process: the state read-modify-write and the read-then-append are one step.
        self._lock = threading.Lock()
        self._channel = channel
        self._ledger = ledger
        self._state = state
        self._clock = clock

    def handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        with self._lock:
            if not request.placement_attempts:
                return self._handle(request)
            return self._handle_outage(request)

    def _handle_outage(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        """Deliver what the placement attempts amount to, then start the episode's five whys lane."""
        outage = self._placement_outage
        if outage is None:
            return ModelLabAlarmDeliveryResult(
                correlation_id=request.correlation_id,
                condition=request.condition,
                outcome=EnumDeliveryOutcome.FAILED,
                deliveries=(),
                cleared=(),
                retried=(),
                state_kept=False,
                failure="placement-outage: the overlay has no placement_outage block",
            )
        if not request.write:
            return self._handle(request.model_copy(update={"placement_attempts": ()}))
        now = self._clock()
        result = self._handle(outage.derive(request, now))
        return outage.finish(result, now)

    def _handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        if not request.write:
            return ModelLabAlarmDeliveryResult(
                correlation_id=request.correlation_id,
                condition=request.condition,
                outcome=EnumDeliveryOutcome.SKIPPED,
                deliveries=(),
                cleared=(),
                retried=(),
                state_kept=False,
            )
        now = self._clock()
        loaded = self._state.load()
        active: dict[str, str] = dict(loaded.get(_ACTIVE, {}))
        window = timedelta(minutes=self._overlay.ledger.dedupe_window_minutes)
        last_row: dict[str, str] = {
            key: stamped
            for key, stamped in dict(loaded.get(_LAST_ROW, {})).items()
            if now - datetime.strptime(stamped, _STAMP).replace(tzinfo=UTC) < window
        }
        pending: dict[str, dict[str, str]] = {
            key: dict(entry) for key, entry in dict(loaded.get(_PENDING, {})).items()
        }
        owner_last: dict[str, str] = {
            key: stamped
            for key, stamped in dict(loaded.get(_OWNER_LAST, {})).items()
            if now - datetime.strptime(stamped, _STAMP).replace(tzinfo=UTC) < window
        }
        owner_pending: dict[str, dict[str, str]] = {
            key: dict(entry)
            for key, entry in dict(loaded.get(_OWNER_PENDING, {})).items()
        }
        owner_open: dict[str, str] = dict(loaded.get(_OWNER_OPEN, {}))
        owner_dispatched: dict[str, str] = {
            key: stamped
            for key, stamped in dict(loaded.get(_OWNER_DISPATCHED, {})).items()
            if now - _parse(stamped)
            < timedelta(hours=self._owners.redispatch_after_hours)
        }
        repeated: dict[str, dict[str, str]] = {
            key: dict(marks) for key, marks in dict(loaded.get(_REPEATED, {})).items()
        }
        fallback_last: dict[str, str] = {
            key: stamped
            for key, stamped in dict(loaded.get(_FALLBACK_LAST, {})).items()
            if now - _parse(stamped) < window
        }
        fallback_pending: dict[str, dict[str, str]] = {
            key: dict(entry)
            for key, entry in dict(loaded.get(_FALLBACK_PENDING, {})).items()
        }
        occurrences: dict[str, int] = dict(loaded.get(_OCCURRENCES, {}))
        #: The subjects whose post this run failed, with the alarm and the reason.
        unposted: dict[str, tuple[ModelLabAlarm, str]] = {}
        prefix = f"{request.condition}:"
        steps: dict[str, ModelAlarmDelivery] = {}
        cleared: list[str] = []
        # A notice that names subjects or scopes ends those episodes only (OMN-28112); one that names none ends
        # every episode of the condition. Named episodes end only here, so a refused notice leaves them open.
        named = bool(
            request.recovery_detail
            and (request.cleared_subjects or request.cleared_scopes)
        )
        if request.outcome is EnumDeliveryCondition.OK:
            ended = [
                key
                for key in active
                if key.startswith(prefix)
                and (
                    not named
                    or key.removeprefix(prefix) in request.cleared_subjects
                    or key.removeprefix(prefix).startswith(request.cleared_scopes)
                )
            ]
            if ended and request.recovery_detail:
                # One notice per request, however many episodes it ends.
                channel, channel_ref, failure = self._send(
                    f"Recovered: {request.recovery_detail}"
                )
                for key in ended:
                    steps[key] = ModelAlarmDelivery(
                        key=key,
                        channel=channel,
                        channel_ref=channel_ref,
                        ledger=EnumDeliveryStep.NOT_DUE,
                        failure=failure,
                    )
                if failure:
                    ended = []
            for key in ended:
                del active[key]
                cleared.append(key)
            # A refused post leaves no active mark, so the first-seen mark is dropped on its own.
            for key in [k for k in owner_open if k.startswith(prefix)]:
                if key not in active:
                    del owner_open[key]

        kept = {a.subject for a in request.alarms} | set(request.held_subjects)
        gone = [
            subject
            for subject in (
                k.removeprefix(prefix)
                for k in dict.fromkeys((*active, *owner_open))
                if k.startswith(prefix)
            )
            if subject.startswith(request.cleared_scopes) and subject not in kept
        ]
        for subject in () if named else (*request.cleared_subjects, *gone):
            key = f"{prefix}{subject}"
            owner_open.pop(key, None)
            if key in active:
                del active[key]
                cleared.append(key)

        work: dict[str, dict[str, str]] = dict(pending)
        owner_work: dict[str, dict[str, str]] = dict(owner_pending)
        retried = tuple(pending)
        if request.outcome is EnumDeliveryCondition.ALARM:
            for alarm in request.alarms:
                key = alarm.key
                once = alarm.condition in self._owners.once_per_window
                since = _parse(active[key]) if key in active else now
                if once:
                    # First seen, not first posted: a late post does not restart the hours.
                    since = _parse(owner_open[key]) if key in owner_open else since
                    owner_open[key] = _iso(since)
                    if (
                        now - since
                        >= timedelta(hours=self._owners.owner_required_after_hours)
                        and key not in owner_pending
                        and key not in owner_dispatched
                    ):
                        owner_work[key] = self._owner_entry(
                            alarm, request.evidence, now, since=since
                        )
                if alarm.condition in self._owners.conditions:
                    # The alarm itself carries its owner: the post and both rows read the same detail.
                    alarm = alarm.model_copy(
                        update={
                            "detail": f"{alarm.detail}; owner "
                            f"{self._responder_owner(alarm.condition, alarm.subject, since)}"
                        }
                    )
                if key in active:
                    steps[key] = self._repeat(
                        alarm,
                        since=active[key],
                        marks=repeated.setdefault(key, {}),
                        owner_work=owner_work,
                        evidence=request.evidence,
                        now=now,
                        once=once,
                    )
                    if steps[key].channel is EnumDeliveryStep.FAILED:
                        unposted[key] = (alarm, steps[key].failure)
                    if alarm.condition in self._owners.counted:
                        occurrences[key] = occurrences.get(key, 1) + 1
                        steps[key] = steps[key].model_copy(
                            update={"occurrences": occurrences[key]}
                        )
                    continue
                channel, channel_ref, failure = self._post(alarm)
                if channel is EnumDeliveryStep.FAILED:
                    unposted[key] = (alarm, failure)
                if channel is EnumDeliveryStep.DELIVERED:
                    # Active only after a delivered post: a failed post leaves the subject
                    # un-marked, so the next request posts it again.
                    active[key] = _iso(now)
                if key in pending:
                    ledger = EnumDeliveryStep.NOT_DUE
                elif key in last_row:
                    ledger = EnumDeliveryStep.SUPPRESSED
                else:
                    ledger = EnumDeliveryStep.NOT_DUE
                    work[key] = {
                        "condition": alarm.condition,
                        "subject": alarm.subject,
                        "detail": alarm.detail,
                        "evidence": request.evidence or "no evidence recorded",
                        "raised_at": _iso(now),
                    }
                owner = EnumDeliveryStep.NOT_DUE
                if (
                    not once
                    and self._owned(alarm.condition)
                    and key not in owner_pending
                ):
                    # A pending entry keeps its raised_at and its pushed flag; the owner step
                    # below retries it. A stamp in the window suppresses the whole owner step.
                    if key in owner_last:
                        owner = EnumDeliveryStep.SUPPRESSED
                    else:
                        owner_work[key] = self._owner_entry(
                            alarm, request.evidence, now, since=now
                        )
                steps[key] = ModelAlarmDelivery(
                    key=key,
                    channel=channel,
                    channel_ref=channel_ref,
                    ledger=ledger,
                    owner=owner,
                    failure=failure,
                )

        for key, entry in work.items():
            step, request_id, failure = self._append(key, entry, now)
            if step is EnumDeliveryStep.FAILED:
                pending[key] = entry
            else:
                pending.pop(key, None)
                last_row[key] = _iso(now)
            prior = steps.get(
                key,
                ModelAlarmDelivery(
                    key=key,
                    channel=EnumDeliveryStep.NOT_DUE,
                    ledger=EnumDeliveryStep.NOT_DUE,
                ),
            )
            steps[key] = prior.model_copy(
                update={
                    "ledger": step,
                    "ledger_request_id": request_id,
                    "failure": "; ".join(
                        part for part in (prior.failure, failure) if part
                    ),
                }
            )

        for key, entry in owner_work.items():
            step, request_id, failure = self._deliver_owner(key, entry)
            if step is EnumDeliveryStep.FAILED:
                owner_pending[key] = entry
            else:
                owner_pending.pop(key, None)
                owner_last[key] = _iso(now)
                if entry["condition"] in self._owners.once_per_window:
                    owner_dispatched[key] = _iso(now)
            prior = steps.get(
                key,
                ModelAlarmDelivery(
                    key=key,
                    channel=EnumDeliveryStep.NOT_DUE,
                    ledger=EnumDeliveryStep.NOT_DUE,
                ),
            )
            steps[key] = prior.model_copy(
                update={
                    "owner": step,
                    "owner_request_id": request_id,
                    "failure": "; ".join(
                        part for part in (prior.failure, failure) if part
                    ),
                }
            )

        self._fall_back(
            unposted=unposted,
            pending=fallback_pending,
            last=fallback_last,
            steps=steps,
            now=now,
        )

        saved: dict[str, Any] = {
            _ACTIVE: active,
            _LAST_ROW: last_row,
            _PENDING: pending,
        }
        if owner_pending:
            saved[_OWNER_PENDING] = owner_pending
        if owner_last:
            saved[_OWNER_LAST] = owner_last
        if owner_open:
            saved[_OWNER_OPEN] = owner_open
        if owner_dispatched:
            saved[_OWNER_DISPATCHED] = owner_dispatched
        if fallback_pending:
            saved[_FALLBACK_PENDING] = fallback_pending
        if fallback_last:
            saved[_FALLBACK_LAST] = fallback_last
        # Only an open episode keeps its repeat marks: one that ended starts over at its next raise.
        open_marks = {
            key: marks for key, marks in repeated.items() if marks and key in active
        }
        if open_marks:
            saved[_REPEATED] = open_marks
        # Only an open episode keeps its count: one that ended starts over at its next raise.
        open_counts = {k: n for k, n in occurrences.items() if k in active}
        if open_counts:
            saved[_OCCURRENCES] = open_counts
        self._state.save(saved)
        deliveries = tuple(steps.values())
        failed = [d for d in deliveries if d.failure]
        ran = any(
            EnumDeliveryStep.DELIVERED in (d.channel, d.ledger, d.owner, d.fallback)
            or EnumDeliveryStep.DUPLICATE in (d.ledger, d.owner)
            for d in deliveries
        )
        outcome = (
            EnumDeliveryOutcome.FAILED
            if failed
            else EnumDeliveryOutcome.DELIVERED
            if ran
            else EnumDeliveryOutcome.NOTHING_NEW
        )
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=outcome,
            deliveries=deliveries,
            cleared=tuple(cleared),
            retried=retried,
            state_kept=True,
            failure="; ".join(f"{d.key}: {d.failure}" for d in failed),
        )

    def _fall_back(
        self,
        *,
        unposted: Mapping[str, tuple[ModelLabAlarm, str]],
        pending: dict[str, dict[str, str]],
        last: dict[str, str],
        steps: dict[str, ModelAlarmDelivery],
        now: datetime,
    ) -> None:
        """Take each alarm the channel did not take over the declared second path, one MSG row per episode.

        A row the ledger refuses is kept and retried on every later request until it lands. The run stays a
        failed run either way: the row is the second path, not a delivered post.
        """
        route = self._overlay.fallback_route
        updates: dict[str, dict[str, object]] = {}
        for key, (alarm, failure) in unposted.items():
            if route is None:
                updates[key] = {"note": "no fallback_route is declared"}
            elif key in pending:
                continue
            elif key in last:
                updates[key] = {"fallback": EnumDeliveryStep.SUPPRESSED}
            else:
                pending[key] = {
                    "condition": alarm.condition,
                    "subject": alarm.subject,
                    "detail": alarm.detail,
                    "failure": failure,
                    "raised_at": _iso(now),
                }
        for key, entry in tuple(pending.items()):
            if route is None:
                # The settings no longer declare a fallback: a kept row has nowhere to go.
                del pending[key]
                continue
            step, request_id, failure = self._append_fallback(route, key, entry, now)
            if step is not EnumDeliveryStep.FAILED:
                del pending[key]
                last[key] = _iso(now)
            updates[key] = {
                "fallback": step,
                "fallback_request_id": request_id,
                "note": failure,
            }
        for key, update in updates.items():
            prior = steps.get(
                key,
                ModelAlarmDelivery(
                    key=key,
                    channel=EnumDeliveryStep.NOT_DUE,
                    ledger=EnumDeliveryStep.NOT_DUE,
                ),
            )
            note = str(update.pop("note", ""))
            update["failure"] = "; ".join(
                part for part in (prior.failure, note) if part
            )
            steps[key] = prior.model_copy(update=update)

    def _append_fallback(
        self,
        route: ModelFallbackRoute,
        key: str,
        entry: Mapping[str, str],
        now: datetime,
    ) -> tuple[EnumDeliveryStep, str, str]:
        settings = self._overlay.ledger
        request_id = str(
            uuid5(
                UUID(settings.request_namespace),
                f"fallback|{key}|{entry['raised_at']}",
            )
        )
        row = render_owner_row(
            to_lane=route.lane,
            ticket=route.ticket,
            lane=settings.lane,
            text=route.text_template.format(
                condition=entry["condition"],
                subject=entry["subject"],
                detail=entry["detail"],
                failure=entry["failure"],
            ),
            stamp=now,
            request_id=request_id,
        )
        try:
            answer = self._ledger.append(request_id=request_id, row=row)
        except LedgerAppendError as exc:
            return (
                EnumDeliveryStep.FAILED,
                request_id,
                f"fallback ledger: {str(exc)[:_FAILURE_LIMIT]}",
            )
        step = (
            EnumDeliveryStep.DUPLICATE
            if answer == "duplicate"
            else EnumDeliveryStep.DELIVERED
        )
        return step, request_id, ""

    def _repeat(
        self,
        alarm: ModelLabAlarm,
        *,
        since: str,
        marks: dict[str, str],
        owner_work: dict[str, dict[str, str]],
        evidence: str,
        now: datetime,
        once: bool = False,
    ) -> ModelAlarmDelivery:
        """A subject already in an episode: post and route again once the interval has passed, else nothing.

        The post and the owner step keep their own marks, so a refused post is retried on the next request
        without queuing the owner a second time.
        """
        channel, channel_ref, failure = EnumDeliveryStep.SUPPRESSED, "", ""
        minutes = self._overlay.repeat_interval_minutes
        # A counted condition's repeat is counted and not sent again (OMN-28112).
        if (
            minutes is not None
            and self._repeats(alarm.condition)
            and alarm.condition not in self._owners.counted
        ):
            interval = timedelta(minutes=minutes)
            opened = _parse(since)
            open_alarm = alarm.model_copy(
                update={"detail": still_open(alarm.detail, since=opened, now=now)}
            )
            if now - _parse(marks.get("posted", since)) >= interval:
                channel, channel_ref, failure = self._post(open_alarm)
                if channel is EnumDeliveryStep.DELIVERED:
                    marks["posted"] = _iso(now)
            if (
                not once
                and self._owned(alarm.condition)
                and now - _parse(marks.get("routed", since)) >= interval
            ):
                owner_work[alarm.key] = self._owner_entry(
                    open_alarm, evidence, now, since=opened
                )
                marks["routed"] = _iso(now)
        return ModelAlarmDelivery(
            key=alarm.key,
            channel=channel,
            channel_ref=channel_ref,
            ledger=EnumDeliveryStep.NOT_DUE,
            failure=failure,
        )

    def _owned(self, condition: str) -> bool:
        return (
            condition in self._owners.conditions
            or condition in self._overlay.owner_routes
        )

    def _responder_owner(self, condition: str, subject: str, since: datetime) -> str:
        settings = self._overlay.ledger
        return self._owners.owner(
            condition=condition,
            subject=subject,
            opened_at=since,
            actor=settings.actor,
            ticket=settings.ticket,
        )

    @staticmethod
    def _owner_entry(
        alarm: ModelLabAlarm, evidence: str, now: datetime, *, since: datetime
    ) -> dict[str, str]:
        return {
            "condition": alarm.condition,
            "subject": alarm.subject,
            "detail": alarm.detail,
            "evidence": evidence or "no evidence recorded",
            "raised_at": _iso(now),
            "since": _iso(since),
            "pushed": "no",
        }

    def _post(self, alarm: Any) -> tuple[EnumDeliveryStep, str, str]:
        settings = self._overlay.channel
        return self._send(
            settings.message_template.format(
                condition=alarm.condition, subject=alarm.subject, detail=alarm.detail
            )
        )

    def _send(self, text: str) -> tuple[EnumDeliveryStep, str, str]:
        receipt = self._channel.send(category=self._overlay.channel.category, text=text)
        if receipt.delivered:
            return EnumDeliveryStep.DELIVERED, receipt.message_ref or "", ""
        return (
            EnumDeliveryStep.FAILED,
            "",
            f"channel: {(receipt.failure or 'refused')[:_FAILURE_LIMIT]}",
        )

    def _append(
        self, key: str, entry: Mapping[str, str], now: datetime
    ) -> tuple[EnumDeliveryStep, str, str]:
        settings = self._overlay.ledger
        # One id per subject per dedupe-window bucket, not per raise: two processes that both read an empty
        # window still send the same id, and the ledger answers the second one duplicate.
        raised = datetime.strptime(entry["raised_at"], _STAMP).replace(tzinfo=UTC)
        bucket = int(raised.timestamp()) // (settings.dedupe_window_minutes * 60)
        request_id = str(uuid5(UUID(settings.request_namespace), f"{key}|{bucket}"))
        if self._ledger_reader is not None:
            try:
                present = self._ledger_reader.has_friction_since(
                    friction_class=settings.friction_class,
                    condition=_cell(entry["condition"]),
                    subject=_cell(entry["subject"]),
                    since=now - timedelta(minutes=settings.dedupe_window_minutes),
                )
            except LedgerReadError as exc:
                return (
                    EnumDeliveryStep.FAILED,
                    request_id,
                    f"ledger-read: {str(exc)[:_FAILURE_LIMIT]}",
                )
            if present:
                return EnumDeliveryStep.SUPPRESSED, request_id, ""
        row = render_ledger_row(
            condition=entry["condition"],
            subject=entry["subject"],
            detail=entry["detail"],
            evidence=entry["evidence"],
            # The host refuses a request id resent with different rows, so every resend carries the
            # first send's stamp: an append whose receipt was lost is answered duplicate.
            stamp=raised,
            raised_at=entry["raised_at"],
            request_id=request_id,
            settings=settings,
        )
        try:
            answer = self._append_row(request_id=request_id, row=row)
        except LedgerAppendError as exc:
            return (
                EnumDeliveryStep.FAILED,
                request_id,
                f"ledger: {str(exc)[:_FAILURE_LIMIT]}",
            )
        step = (
            EnumDeliveryStep.DUPLICATE
            if answer == "duplicate"
            else EnumDeliveryStep.DELIVERED
        )
        return step, request_id, ""

    def _append_row(self, *, request_id: str, row: str) -> str:
        """Append, answering ``duplicate`` when the host already holds a row under this id.

        Each id names one episode's row, so a clash means that row is on the ledger under an earlier rendering:
        an earlier send whose receipt was lost. Resending can never be accepted. Every other refusal is raised.
        """
        try:
            return self._ledger.append(request_id=request_id, row=row)
        except LedgerAppendError as exc:
            if CLASH_MARK not in str(exc):
                raise
            return "duplicate"

    def _deliver_owner(
        self, key: str, entry: dict[str, str]
    ) -> tuple[EnumDeliveryStep, str, str]:
        """The owner step: one push notice, then one MSG row, each retried until it lands."""
        settings = self._overlay.ledger
        route = self._overlay.owner_routes.get(entry["condition"])
        answered = entry["condition"] in self._owners.conditions
        if route is None and not answered:
            # The overlay no longer routes this condition: a kept entry has nothing left to deliver.
            return EnumDeliveryStep.NOT_DUE, "", ""
        request_id = str(
            uuid5(UUID(settings.request_namespace), f"owner|{key}|{entry['raised_at']}")
        )
        evidence = _cell(entry["evidence"], limit=settings.evidence_limit)
        filled = {
            "condition": entry["condition"],
            "subject": entry["subject"],
            "detail": entry["detail"],
            "evidence": evidence,
        }
        failures: list[str] = []
        # A route's push notice stays the route's; a condition the responder owns needs no route to get its row.
        if route is not None and entry.get("pushed", "no") == "no":
            receipt = self._channel.send(
                category=route.push_category,
                text=route.push_template.format(**filled),
            )
            if receipt.delivered:
                entry["pushed"] = "yes"
            else:
                failures.append(
                    f"channel: {(receipt.failure or 'refused')[:_FAILURE_LIMIT]}"
                )
        text = (
            route.text_template.format(**filled)
            if route is not None
            else "owner request: lab alarm {condition} on {subject}: {detail}; "
            "evidence: {evidence}".format(**filled)
        )
        to_lane = (
            self._responder_owner(
                entry["condition"],
                entry["subject"],
                _parse(entry.get("since", entry["raised_at"])),
            )
            if answered
            else route.lane
            if route is not None
            else ""
        )
        row = render_owner_row(
            to_lane=to_lane,
            ticket=route.ticket if route is not None else settings.ticket,
            lane=settings.lane,
            text=text,
            stamp=_parse(entry["raised_at"]),
            request_id=request_id,
        )
        try:
            answer = self._append_row(request_id=request_id, row=row)
        except LedgerAppendError as exc:
            failures.append(f"ledger: {str(exc)[:_FAILURE_LIMIT]}")
            return EnumDeliveryStep.FAILED, request_id, "; ".join(failures)
        if failures:
            return EnumDeliveryStep.FAILED, request_id, "; ".join(failures)
        step = (
            EnumDeliveryStep.DUPLICATE
            if answer == "duplicate"
            else EnumDeliveryStep.DELIVERED
        )
        return step, request_id, ""


def events_for(
    result: ModelLabAlarmDeliveryResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, one event per subject, then the completed or the failed terminal."""
    cid = result.correlation_id
    chain: list[tuple[str, dict[str, object]]] = [
        (
            topics["delivery_started"],
            {"correlation_id": cid, "condition": result.condition},
        )
    ]
    chain.extend(
        (
            topics["delivery_alarm"],
            {
                "correlation_id": cid,
                "key": d.key,
                "channel": d.channel.value,
                "ledger": d.ledger.value,
                "owner": d.owner.value,
                "fallback": d.fallback.value,
                "five_whys": d.five_whys.value,
            },
        )
        for d in result.deliveries
    )
    failed = result.outcome is EnumDeliveryOutcome.FAILED
    chain.append(
        (
            topics["delivery_failed" if failed else "delivery_completed"],
            {
                "correlation_id": cid,
                "condition": result.condition,
                "outcome": result.outcome.value,
                "cleared": list(result.cleared),
                "retried": list(result.retried),
                "failure": result.failure,
            },
        )
    )
    return chain


def parse_command(body: bytes) -> ModelLabAlarmDeliveryRequest | str:
    """The request in a body, or the bad-payload failure naming why."""
    try:
        return ModelLabAlarmDeliveryRequest.model_validate_json(body)
    except ValidationError as exc:
        return "bad-payload:" + ",".join(
            ".".join(str(p) for p in e["loc"]) or "body" for e in exc.errors()
        )


__all__ = [
    "HandlerLabAlarmDeliver",
    "events_for",
    "load_topics",
    "parse_command",
    "render_ledger_row",
    "render_owner_row",
]
