# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_ci_overflow_reducer: a pure fold, no I/O, no clock, no state."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from omnimarket.models.ci_overflow import (
    EnumOverflowMode,
    EnumOverflowPhase,
    EnumOverflowReason,
    EnumOverflowRunStatus,
    EnumOverflowStart,
    ModelAsked,
    ModelBacklogRead,
    ModelDecided,
    ModelHostReported,
    ModelOverflowDay,
    ModelOverflowEvent,
    ModelOverflowHost,
    ModelOverflowLoad,
    ModelOverflowMeasured,
    ModelOverflowOffer,
    ModelOverflowRecord,
    ModelOverflowReduced,
    ModelOverflowReduceRequest,
    ModelOverflowReduction,
    ModelOverflowSighting,
    ModelOverflowState,
    ModelOverflowStep,
    ModelReportRead,
    ModelRunsSeen,
    ModelStartAnswered,
    ModelTimePassed,
)


class HandlerCiOverflowReducer:
    """Give one new state for one event."""

    def handle(self, request: ModelOverflowReduceRequest) -> ModelOverflowReduction:
        return reduce(request.state, request.event)


def empty_state(at: datetime) -> ModelOverflowState:
    """The state when there is no row yet: nothing loaded, nothing asked, nothing counted."""
    return ModelOverflowState(
        entity_id="ci_overflow",
        load=ModelOverflowLoad(hosts=(), overtaxed_since=None, last_recovery_at=None),
        records=(),
        today=ModelOverflowDay(
            day=at.astimezone(UTC).date(),
            runs=0,
            estimated_micro_usd=0,
            closed_estimated_micro_usd=0,
        ),
        asked_floor=None,
    )


def fold_backlog(
    record: ModelOverflowRecord, event: ModelBacklogRead
) -> ModelOverflowRecord:
    """The first reading of an asked question is kept; every later one changes nothing."""
    if record.phase is not EnumOverflowPhase.ASKED or record.backlog is not None:
        return record
    return record.model_copy(update={"backlog": event.backlog})


def dispatch(
    state: ModelOverflowState, today: ModelOverflowDay, event: ModelOverflowEvent
) -> tuple[ModelOverflowLoad, tuple[ModelOverflowRecord, ...]]:
    """The load and every record after the one fold for the event's kind; nothing is pruned."""
    load = state.load
    records = state.records
    match event:
        case ModelHostReported():
            load = fold_load(load, event)
        case ModelAsked():
            records = fold_asked(state, event)
        case ModelBacklogRead():
            records = tuple(
                fold_backlog(item, event) if item.ask.ask_id == event.ask_id else item
                for item in records
            )
        case ModelDecided():
            offer = ModelOverflowOffer(
                event=event,
                day=today.day,
                places_left=event.day_limit - today.runs,
                cost_places_left=None
                if event.decision.cost_allows_runs is None
                else event.decision.cost_allows_runs - today.runs,
                load=load,
            )
            records = tuple(
                fold_decided(item, offer)
                if item.ask.ask_id == event.decision.ask_id
                else item
                for item in records
            )
        case ModelStartAnswered():
            records = tuple(
                fold_start(item, event) if item.ask.ask_id == event.ask_id else item
                for item in records
            )
        case ModelRunsSeen():
            runs = sorted(event.runs, key=lambda run: run.run_id)
            seen: list[ModelOverflowRecord] = []
            for item in records:
                for run in runs:
                    if run.ask_id == item.ask.ask_id:
                        sighting = ModelOverflowSighting(run=run, at=event.at)
                        item = fold_seen(item, sighting)
                seen.append(item)
            records = tuple(seen)
        case ModelReportRead():
            records = tuple(
                fold_report(item, event) if item.ask.ask_id == event.ask_id else item
                for item in records
            )
        case ModelTimePassed():
            records = tuple(fold_time(item, event) for item in records)
    return load, records


def fold_host(
    load: ModelOverflowLoad, event: ModelHostReported
) -> tuple[ModelOverflowHost, ...]:
    age = timedelta(seconds=event.terms.max_age_seconds)
    for measured_entry in load.measured:
        if (
            measured_entry.host == event.host
            and measured_entry.measured_at >= event.seen_at
        ):
            return load.hosts
    if event.seen_at < event.at - age or event.seen_at > event.at + age:
        return load.hosts
    is_over = event.load_per_core >= event.terms.load_bar or (
        event.cpu_pressure is not None
        and event.terms.pressure_bar is not None
        and event.cpu_pressure >= event.terms.pressure_bar
    )
    new_entry = ModelOverflowHost(
        host=event.host,
        is_over=is_over,
        seen_at=min(event.seen_at, event.at),
        measured_at=event.seen_at,
    )
    best_by_host: dict[str, ModelOverflowHost] = {}
    for host_entry in load.hosts:
        if host_entry.host == event.host:
            continue
        if host_entry.seen_at > event.at + age:
            continue
        existing = best_by_host.get(host_entry.host)
        if existing is None or host_entry.seen_at > existing.seen_at:
            best_by_host[host_entry.host] = host_entry
    result = (*best_by_host.values(), new_entry)
    return tuple(sorted(result, key=lambda entry: entry.host))


def fold_load(load: ModelOverflowLoad, event: ModelHostReported) -> ModelOverflowLoad:
    if load.judged_at is not None and event.at < load.judged_at:
        return load
    if load.terms is not None and load.terms != event.terms:
        base = load.model_copy(update={"hosts": (), "overtaxed_since": None})
    else:
        base = load
    hosts = fold_host(base, event)
    if hosts == base.hosts:
        return base

    def enough(entries: tuple[ModelOverflowHost, ...]) -> bool:
        seen: set[str] = set()
        for entry in entries:
            if (
                entry.host in event.terms.runner_hosts
                and entry.is_over
                and event.at - entry.seen_at
                <= timedelta(seconds=event.terms.max_age_seconds)
            ):
                seen.add(entry.host)
        return len(seen) >= event.terms.min_hosts

    if enough(hosts):
        overtaxed_since = (
            base.overtaxed_since
            if base.overtaxed_since is not None and enough(base.hosts)
            else event.at
        )
        last_recovery_at = base.last_recovery_at
    else:
        overtaxed_since = None
        last_recovery_at = (
            event.at if base.overtaxed_since is not None else base.last_recovery_at
        )
    measured_list: list[ModelOverflowMeasured] = []
    replaced = False
    for entry in base.measured:
        if entry.host == event.host:
            measured_list.append(
                ModelOverflowMeasured(host=event.host, measured_at=event.seen_at)
            )
            replaced = True
        else:
            measured_list.append(entry)
    if not replaced:
        measured_list.append(
            ModelOverflowMeasured(host=event.host, measured_at=event.seen_at)
        )
    measured = tuple(sorted(measured_list, key=lambda entry: entry.host))
    return base.model_copy(
        update={
            "hosts": hosts,
            "overtaxed_since": overtaxed_since,
            "last_recovery_at": last_recovery_at,
            "measured": measured,
            "terms": event.terms,
            "judged_at": event.at,
        }
    )


def roll_day(today: ModelOverflowDay, at: datetime) -> ModelOverflowDay:
    day = at.astimezone(UTC).date()
    if day > today.day:
        return ModelOverflowDay(
            day=day, runs=0, estimated_micro_usd=0, closed_estimated_micro_usd=0
        )
    return today


def fold_asked(
    state: ModelOverflowState, event: ModelAsked
) -> tuple[ModelOverflowRecord, ...]:
    for record in state.records:
        if record.ask.ask_id == event.ask.ask_id:
            if record.ask != event.ask:
                return state.records
            updated = record.model_copy(
                update={"last_asked_at": max(record.last_asked_at, event.at)}
            )
            return tuple(updated if item is record else item for item in state.records)
    if event.ask.ask_id.version != 7:
        return state.records
    if (event.ask.asked_at - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(
        microseconds=1
    ) != (event.ask.ask_id.int >> 80) * 1000:
        return state.records
    if state.asked_floor is not None and event.ask.asked_at <= state.asked_floor:
        return state.records
    if event.ask.asked_at > event.at + timedelta(seconds=event.max_age_seconds):
        return state.records
    asked_from = min(event.ask.asked_at, event.at)
    new_pair = (event.ask.workflow_run_id, event.ask.workflow_run_attempt)
    same_group = [
        record
        for record in state.records
        if record.ask.repository == event.ask.repository
        and record.ask.job_key == event.ask.job_key
        and record.ask.pull_request == event.ask.pull_request
    ]
    if event.at - asked_from > timedelta(seconds=event.start_limit_seconds):
        new_record = ModelOverflowRecord(
            ask=event.ask,
            phase=EnumOverflowPhase.STAYED,
            reason=EnumOverflowReason.NO_DECISION,
            asked_from=asked_from,
            last_asked_at=event.at,
            backlog=None,
            decision=None,
            reserved_at=None,
            reserved_on=None,
            expires_at=None,
            running_at=None,
            closed_at=event.at,
            own_run=None,
        )
        return tuple(
            sorted(
                (*state.records, new_record),
                key=lambda record: (record.asked_from, record.ask.ask_id),
            )
        )
    if any(
        (record.ask.workflow_run_id, record.ask.workflow_run_attempt) > new_pair
        for record in same_group
    ):
        new_record = ModelOverflowRecord(
            ask=event.ask,
            phase=EnumOverflowPhase.STAYED,
            reason=EnumOverflowReason.SUPERSEDED,
            asked_from=asked_from,
            last_asked_at=event.at,
            backlog=None,
            decision=None,
            reserved_at=None,
            reserved_on=None,
            expires_at=None,
            running_at=None,
            closed_at=event.at,
            own_run=None,
        )
        return tuple(
            sorted(
                (*state.records, new_record),
                key=lambda record: (record.asked_from, record.ask.ask_id),
            )
        )
    new_record = ModelOverflowRecord(
        ask=event.ask,
        phase=EnumOverflowPhase.ASKED,
        reason=None,
        asked_from=asked_from,
        last_asked_at=event.at,
        backlog=None,
        decision=None,
        reserved_at=None,
        reserved_on=None,
        expires_at=None,
        running_at=None,
        closed_at=None,
        own_run=None,
    )
    updated_records: list[ModelOverflowRecord] = []
    for record in state.records:
        if (
            record.ask.repository == event.ask.repository
            and record.ask.job_key == event.ask.job_key
            and record.ask.pull_request == event.ask.pull_request
            and (record.ask.workflow_run_id, record.ask.workflow_run_attempt) < new_pair
            and record.phase
            in (
                EnumOverflowPhase.ASKED,
                EnumOverflowPhase.RESERVED,
                EnumOverflowPhase.STARTED,
                EnumOverflowPhase.RUNNING,
                EnumOverflowPhase.ENDED,
            )
        ):
            updated_records.append(
                record.model_copy(
                    update={
                        "reason": EnumOverflowReason.SUPERSEDED,
                        "closed_at": event.at,
                        "phase": EnumOverflowPhase.STAYED
                        if record.phase == EnumOverflowPhase.ASKED
                        else EnumOverflowPhase.GAVE_UP,
                    }
                )
            )
        else:
            updated_records.append(record)
    return tuple(
        sorted(
            (*updated_records, new_record),
            key=lambda record: (record.asked_from, record.ask.ask_id),
        )
    )


def fold_decided(
    record: ModelOverflowRecord, offer: ModelOverflowOffer
) -> ModelOverflowRecord:
    if record.phase is not EnumOverflowPhase.ASKED or record.backlog is None:
        return record
    event = offer.event
    decision = event.decision
    if decision.goes and (
        decision.job is None
        or decision.job.repository != record.ask.repository
        or decision.job.job_key != record.ask.job_key
    ):
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": EnumOverflowReason.NO_DECISION,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    if not decision.goes:
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": decision.reason,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    if event.at - record.asked_from > timedelta(seconds=event.start_limit_seconds):
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": EnumOverflowReason.NO_DECISION,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    if event.at - record.last_asked_at > timedelta(seconds=event.caller_gone_seconds):
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": EnumOverflowReason.CALLER_GONE,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    if event.mode is EnumOverflowMode.OFF:
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": EnumOverflowReason.SWITCHED_OFF,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    if event.mode is EnumOverflowMode.SHADOW:
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": EnumOverflowReason.SHADOW_ONLY,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    if decision.reason is EnumOverflowReason.MACHINES_OVERLOADED:
        if decision.terms != event.terms or offer.load.terms != event.terms:
            return record.model_copy(
                update={
                    "phase": EnumOverflowPhase.STAYED,
                    "reason": EnumOverflowReason.RUNNERS_FREE,
                    "decision": decision,
                    "closed_at": event.at,
                }
            )
        if (
            offer.load.overtaxed_since is None
            or offer.load.overtaxed_since != decision.overtaxed_since
        ):
            return record.model_copy(
                update={
                    "phase": EnumOverflowPhase.STAYED,
                    "reason": EnumOverflowReason.RUNNERS_FREE,
                    "decision": decision,
                    "closed_at": event.at,
                }
            )
        over_hosts = {
            entry.host
            for entry in offer.load.hosts
            if entry.host in event.terms.runner_hosts
            and entry.is_over
            and timedelta(0)
            <= event.at - entry.seen_at
            <= timedelta(seconds=event.terms.max_age_seconds)
        }
        if len(over_hosts) < event.terms.min_hosts:
            return record.model_copy(
                update={
                    "phase": EnumOverflowPhase.STAYED,
                    "reason": EnumOverflowReason.RUNNERS_FREE,
                    "decision": decision,
                    "closed_at": event.at,
                }
            )
        if event.at - offer.load.overtaxed_since < timedelta(
            seconds=event.overload_hold_seconds
        ):
            return record.model_copy(
                update={
                    "phase": EnumOverflowPhase.STAYED,
                    "reason": EnumOverflowReason.RUNNERS_FREE,
                    "decision": decision,
                    "closed_at": event.at,
                }
            )
    if offer.places_left <= 0:
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": EnumOverflowReason.DAY_LIMIT,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    if offer.cost_places_left is not None and offer.cost_places_left <= 0:
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.STAYED,
                "reason": EnumOverflowReason.DAY_COST,
                "decision": decision,
                "closed_at": event.at,
            }
        )
    return record.model_copy(
        update={
            "phase": EnumOverflowPhase.RESERVED,
            "decision": decision,
            "reserved_at": event.at,
            "reserved_on": offer.day,
            "expires_at": event.at + timedelta(seconds=event.start_limit_seconds),
        }
    )


def fold_start(
    record: ModelOverflowRecord, event: ModelStartAnswered
) -> ModelOverflowRecord:
    if record.phase is not EnumOverflowPhase.RESERVED:
        return record
    if (
        event.start is EnumOverflowStart.ACCEPTED
        or event.start is EnumOverflowStart.UNKNOWN
    ):
        return record.model_copy(update={"phase": EnumOverflowPhase.STARTED})
    if event.start is EnumOverflowStart.REFUSED:
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.GAVE_UP,
                "reason": EnumOverflowReason.START_REFUSED,
                "closed_at": event.at,
            }
        )
    return record


def fold_seen(
    record: ModelOverflowRecord, sighting: ModelOverflowSighting
) -> ModelOverflowRecord:
    run = sighting.run
    if record.phase in (
        EnumOverflowPhase.ASKED,
        EnumOverflowPhase.STAYED,
        EnumOverflowPhase.ENDED,
        EnumOverflowPhase.ACCEPTED,
    ):
        return record
    decision = record.decision
    if decision is None:
        return record
    job = decision.job
    if job is None:
        return record
    if run.repository != job.repository:
        return record
    if (
        run.workflow_path is None
        or run.workflow_path.split("@", 1)[0]
        != ".github/workflows/" + job.workflow_file
    ):
        return record
    if run.event != "workflow_dispatch":
        return record
    if run.head_commit != record.ask.head_commit:
        return record
    if run.attempt != 1:
        return record
    own_run = record.own_run
    if own_run is not None and (
        own_run.run_id != run.run_id
        or own_run.status
        in (
            EnumOverflowRunStatus.SUCCESS,
            EnumOverflowRunStatus.FAILURE,
            EnumOverflowRunStatus.NO_RESULT,
        )
    ):
        return record
    if (
        record.phase is EnumOverflowPhase.RUNNING
        and run.status is EnumOverflowRunStatus.QUEUED
    ):
        return record
    if record.phase is EnumOverflowPhase.GAVE_UP:
        return record.model_copy(update={"own_run": run})
    if run.status is EnumOverflowRunStatus.QUEUED:
        return record.model_copy(
            update={"own_run": run, "phase": EnumOverflowPhase.STARTED}
        )
    if run.status is EnumOverflowRunStatus.IN_PROGRESS:
        return record.model_copy(
            update={
                "own_run": run,
                "phase": EnumOverflowPhase.RUNNING,
                "running_at": record.running_at
                if record.running_at is not None
                else sighting.at,
            }
        )
    if run.status in (EnumOverflowRunStatus.SUCCESS, EnumOverflowRunStatus.FAILURE):
        return record.model_copy(
            update={"own_run": run, "phase": EnumOverflowPhase.ENDED}
        )
    return record.model_copy(
        update={
            "own_run": run,
            "phase": EnumOverflowPhase.GAVE_UP,
            "reason": EnumOverflowReason.NO_RESULT,
            "closed_at": sighting.at,
        }
    )


def report_name(record: ModelOverflowRecord, attempt: int) -> str:
    if record.decision is None or record.decision.job is None:
        raise ValueError("no approved job")
    return "-".join(
        [
            record.decision.job.report_prefix,
            record.ask.tested_commit,
            str(record.ask.ask_id),
            str(attempt),
        ]
    )


def fold_report(
    record: ModelOverflowRecord, event: ModelReportRead
) -> ModelOverflowRecord:
    if record.phase is not EnumOverflowPhase.ENDED:
        return record
    if record.own_run is None:
        return record
    if event.run_id != record.own_run.run_id:
        return record
    if report_name(record, 1) in event.names:
        return record.model_copy(
            update={"phase": EnumOverflowPhase.ACCEPTED, "closed_at": event.at}
        )
    if event.is_complete:
        return record.model_copy(
            update={
                "phase": EnumOverflowPhase.GAVE_UP,
                "reason": EnumOverflowReason.NO_REPORT,
                "closed_at": event.at,
            }
        )
    return record


def fold_time(
    record: ModelOverflowRecord, event: ModelTimePassed
) -> ModelOverflowRecord:
    if record.phase not in (
        EnumOverflowPhase.ASKED,
        EnumOverflowPhase.RESERVED,
        EnumOverflowPhase.STARTED,
        EnumOverflowPhase.RUNNING,
        EnumOverflowPhase.ENDED,
    ):
        return record
    reason: EnumOverflowReason | None = None
    if event.at - record.last_asked_at > timedelta(seconds=event.caller_gone_seconds):
        reason = EnumOverflowReason.CALLER_GONE
    elif (
        record.phase is EnumOverflowPhase.ASKED
        and event.at - record.asked_from > timedelta(seconds=event.start_limit_seconds)
    ):
        reason = EnumOverflowReason.NO_DECISION
    elif (
        record.phase in (EnumOverflowPhase.RESERVED, EnumOverflowPhase.STARTED)
        and record.expires_at is not None
        and event.at > record.expires_at
    ):
        reason = EnumOverflowReason.START_TOO_LATE
    elif record.phase in (EnumOverflowPhase.RUNNING, EnumOverflowPhase.ENDED):
        since = (
            record.running_at if record.running_at is not None else record.reserved_at
        )
        if since is not None and event.at - since > timedelta(
            seconds=event.finish_limit_seconds
        ):
            reason = EnumOverflowReason.FINISH_TOO_LATE
    if reason is None:
        return record
    phase = (
        EnumOverflowPhase.STAYED
        if record.phase is EnumOverflowPhase.ASKED
        else EnumOverflowPhase.GAVE_UP
    )
    return record.model_copy(
        update={"reason": reason, "closed_at": event.at, "phase": phase}
    )


def is_due(record: ModelOverflowRecord, event: ModelTimePassed) -> bool:
    if record.phase in (
        EnumOverflowPhase.RESERVED,
        EnumOverflowPhase.STARTED,
        EnumOverflowPhase.RUNNING,
        EnumOverflowPhase.ENDED,
    ):
        return True
    if record.phase != EnumOverflowPhase.GAVE_UP:
        return False
    if record.reserved_at is None:
        return False
    if record.reason is EnumOverflowReason.START_REFUSED:
        return False
    if record.own_run is not None and record.own_run.status in (
        EnumOverflowRunStatus.SUCCESS,
        EnumOverflowRunStatus.FAILURE,
        EnumOverflowRunStatus.NO_RESULT,
    ):
        return False
    return event.at - record.reserved_at <= timedelta(
        minutes=event.outside_lifetime_minutes
    )


def is_kept(record: ModelOverflowRecord, event: ModelTimePassed) -> bool:
    if record.phase in (
        EnumOverflowPhase.ASKED,
        EnumOverflowPhase.RESERVED,
        EnumOverflowPhase.STARTED,
        EnumOverflowPhase.RUNNING,
        EnumOverflowPhase.ENDED,
    ):
        return True
    if is_due(record, event):
        return True
    if record.closed_at is not None and event.at - record.closed_at <= timedelta(
        minutes=event.keep_minutes
    ):
        return True
    return False


def count_step(today: ModelOverflowDay, step: ModelOverflowStep) -> ModelOverflowDay:
    runs = today.runs
    if step.after.phase == EnumOverflowPhase.RESERVED and (
        step.before is None or step.before.phase != EnumOverflowPhase.RESERVED
    ):
        runs += 1
    if (
        step.before is not None
        and step.before.phase == EnumOverflowPhase.RESERVED
        and step.after.phase == EnumOverflowPhase.GAVE_UP
        and step.after.reason == EnumOverflowReason.START_REFUSED
        and step.before.reserved_on == today.day
    ):
        runs -= 1
    estimated_micro_usd = today.estimated_micro_usd
    closed_estimated_micro_usd = today.closed_estimated_micro_usd
    after_ended = step.after.own_run is not None and step.after.own_run.status in (
        EnumOverflowRunStatus.SUCCESS,
        EnumOverflowRunStatus.FAILURE,
        EnumOverflowRunStatus.NO_RESULT,
    )
    before_ended = (
        step.before is not None
        and step.before.own_run is not None
        and step.before.own_run.status
        in (
            EnumOverflowRunStatus.SUCCESS,
            EnumOverflowRunStatus.FAILURE,
            EnumOverflowRunStatus.NO_RESULT,
        )
    )
    if after_ended and not before_ended and step.after.own_run is not None:
        cost = step.after.own_run.minutes * step.micro_usd_per_minute
        if step.before is not None and step.before.phase in (
            EnumOverflowPhase.STAYED,
            EnumOverflowPhase.ACCEPTED,
            EnumOverflowPhase.GAVE_UP,
        ):
            closed_estimated_micro_usd += cost
        else:
            estimated_micro_usd += cost
    return today.model_copy(
        update={
            "runs": runs,
            "estimated_micro_usd": estimated_micro_usd,
            "closed_estimated_micro_usd": closed_estimated_micro_usd,
        }
    )


def reduce(
    state: ModelOverflowState | None, event: ModelOverflowEvent
) -> ModelOverflowReduction:
    base = state if state is not None else empty_state(event.at)
    today = roll_day(base.today, event.at)
    load, folded = dispatch(base, today, event)
    before: dict[UUID, ModelOverflowRecord] = {
        entry.ask.ask_id: entry for entry in base.records
    }
    price = event.micro_usd_per_minute if isinstance(event, ModelRunsSeen) else 0
    for entry in folded:
        previous = before.get(entry.ask.ask_id)
        if previous is None or previous != entry:
            today = count_step(
                today,
                ModelOverflowStep(
                    before=previous, after=entry, micro_usd_per_minute=price
                ),
            )
    changed = False
    for entry in folded:
        previous = before.get(entry.ask.ask_id)
        if (
            previous is None
            or previous.phase != entry.phase
            or previous.backlog != entry.backlog
        ):
            changed = True
    ordered = tuple(
        sorted(folded, key=lambda entry: (entry.asked_from, entry.ask.ask_id))
    )
    floor = base.asked_floor
    records = ordered
    if isinstance(event, ModelTimePassed):
        kept: list[ModelOverflowRecord] = []
        for entry in ordered:
            if is_kept(entry, event):
                kept.append(entry)
            elif floor is None or entry.ask.asked_at > floor:
                floor = entry.ask.asked_at
        records = tuple(kept)
    if isinstance(event, ModelAsked):
        ask_id: UUID | None = event.ask.ask_id
    elif isinstance(event, ModelDecided):
        ask_id = event.decision.ask_id
    elif isinstance(event, ModelBacklogRead | ModelStartAnswered | ModelReportRead):
        ask_id = event.ask_id
    else:
        ask_id = None
    record: ModelOverflowRecord | None = None
    if ask_id is not None:
        for entry in records:
            if entry.ask.ask_id == ask_id:
                record = entry
                break
    if isinstance(event, ModelAsked) and record is not None and record.ask != event.ask:
        record = None
    if isinstance(event, ModelTimePassed):
        due = tuple(entry for entry in records if is_due(entry, event))
    elif isinstance(event, ModelAsked):
        due = tuple(
            entry
            for entry in records
            if entry.phase == EnumOverflowPhase.GAVE_UP
            and entry.ask.ask_id in before
            and before[entry.ask.ask_id].phase != EnumOverflowPhase.GAVE_UP
        )
    else:
        due = ()
    return ModelOverflowReduction(
        state=ModelOverflowState(
            entity_id="ci_overflow",
            load=load,
            records=records,
            today=today,
            asked_floor=floor,
        ),
        reduced=ModelOverflowReduced(
            correlation_id=event.correlation_id,
            cause=event.kind,
            changed=changed,
            ask_id=ask_id,
            record=record,
            due=due,
            load=load,
            today=today,
        ),
    )


__all__ = ["HandlerCiOverflowReducer"]
