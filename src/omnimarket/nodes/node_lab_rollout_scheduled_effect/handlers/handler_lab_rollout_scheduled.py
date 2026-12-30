# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab Kubernetes rollout on the runtime's schedule (OMN-27589).

Shape of HandlerBusLoginExposureScheduled: handle takes the runtime tick. A tick inside the settings' interval returns
nothing; the tick that is due reads the registry tags and the running images through the ports, asks the shared
rollout decision, applies the one roll it returns, checks sign-in and answer, rolls back when the check fails, and
writes one STATUS row (from-tag, to-tag, verdict). While a branch deploy's pin is in force the run rolls nothing and says
which branch holds the namespace until when; a lapsed pin is removed and the run rolls as usual. The applier moves a runtime
workload the overlay does not carry along with the roll. A roll that still leaves a workload on another tag is a failed run and is held: the same roll is not applied again until the newest tag or the running tags
change, because each apply restarts the namespace's sign-in server and API for nothing (OMN-27834). An apply refused
before its first change (the contract's apply_refused_before_change) is not rolled back or held: the next due run tries
again (OMN-28116).

A busy host pauses a scheduled roll (contract busy_pause, handler_lab_roll_gate, OMN-28116). When the apply or the check stops only because a rollout wait
ran out and no container has failed, nothing is rolled back: the run records the pause, gives the day's start back and
writes a paused row. The next due run applies the same roll again, so only the runtimes that are left move. A pause is
bounded by the max_paused_minutes settings row, or with no row by the end of its UTC day: after that, the run takes the
way back, unless a hold forbids an apply. A newer build replaces a paused roll, keeping its from-tag and first pause time. A failed container, found then or on any later
run while paused (outside the roll window too), takes the way back, unless a roll hold or a member hold that cannot be
kept forbids an apply; then the run fails and names both. A pause is dropped when a branch pin takes the namespace, the
registry no longer lists its tag or a newer build already runs. Unbound settings (cadence, namespace and maximum age, from the settings store) log once and return nothing; an unbound port,
an unreadable source, a failed roll or an alarm is a failed run event that names it, never a silent skip.

A roll whose check passed records its tag as the namespace's proven build. A namespace that follows another one's
record never rolls to a newer build than the recorded one, and rolls nothing when there is no record or the registry
does not list its tag (OMN-28156).

Every due run also reads each CronJob image of the watched namespaces and writes one STATUS row (verdict stale_pins)
naming every pin built more than max_age_hours ago; the same set of pins is named again only after the repeat interval.
A namespace that follows no other one passes the factory image of its recorded proven build to the apply when the
registry lists it and the deploy credential may place it, and says in the roll's row which of these it was (OMN-28116).

The same run reads the omnimarket commit each watched CronJob image holds and writes one STATUS row (verdict
merged_not_running) naming every CronJob whose image lacks a change to a node it runs that merged more than
merged_not_running_max_age_hours ago, and every CronJob it could not read (OMN-28116).

After the roll, the run reads the commit the runtime Deployment's image holds and writes a merged_not_running row when
it lacks a runtime change merged more than runtime_merged_not_running_max_age_hours ago, naming the newest such change
and the tag still running, or when that image cannot be read. While a branch deploy runs its pinned tag, only changes
merged after the pin time count: the branch build carries the earlier ones (OMN-27589).

A recorded roll hold names the commit the namespace waits for, its owner and its expiry. While it holds, the run applies
nothing and the runtime row still counts every missing change and names the hold. The run removes the hold once the newest
build holds the commit or the hold expires, and rolls as usual. A record that does not load applies nothing and is a
failed run (OMN-27589).

A roll that brings new schema steps applies only after every database of the namespace has a backup completed that day
whose restore was read back. Until then the run applies nothing and writes one held row per cause and day naming what
is missing; a backup that cannot be read makes it a failed run (OMN-27589).

A recorded member hold keeps one member on its image until it expires: that member takes no part in any read, apply or
rollback of the run. A due roll then passes the gate (handler_lab_roll_gate): the daily window, one start a day and no
delegation run in flight; a roll that waits applies nothing and the next tick asks again. After the check passed the
work record writer moves to the same build, last and alone; if it does not come up it goes back and the run is failed.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Literal

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.lab_rollout_decision import (
    build_time,
    decide_lab_rollout,
    pin_age,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelLabRolloutDecisionRequest,
    ModelRoll,
)
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    LabRolloutBundleMissingError,
    LabRolloutCommandError,
    LabRolloutConfigError,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.failure_lines import (
    failure_summary,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelCronJobPin,
    ModelFailedRollAlarmRequest,
    ModelLabBranchPin,
    ModelLabMemberHold,
    ModelLabRollDay,
    ModelLabRollGateRequest,
    ModelLabRolloutSettings,
    ModelLabRollPause,
    ModelLabRollPauseRequest,
    ModelMergedChange,
    ModelPinAlarm,
    ModelProvenBuild,
    ModelRecordWriterMoveRequest,
    ModelRolloutStatusRow,
    ModelSchemaBackupRequest,
    ModelSchemaBackupResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.protocols.protocol_lab_rollout_ports import (
    LabRolloutPorts,
    ProtocolProvenBuild,
    ProtocolScheduledRoll,
)

NODE_NAME = "node_lab_rollout_scheduled_effect"


class HandlerLabRolloutScheduled:
    """Gate on the schedule, run one rollout, return the run event."""

    def __init__(
        self,
        *,
        settings: ModelLabRolloutSettings | None = None,
        ports: LabRolloutPorts | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._ports = ports
        self._settings = settings
        self._gate = (
            ScheduleGate(NODE_NAME, declaration=settings)
            if settings is not None
            else None
        )
        self._clock = clock
        self._noted = False
        self._held: ModelRoll | None = None
        self._pin_alarm: ModelPinAlarm | None = None
        self._lag_alarm: ModelPinAlarm | None = None
        self._runtime_lag_alarm: ModelPinAlarm | None = None
        self._backup_alarm: ModelPinAlarm | None = None
        self._run_row: ModelRolloutStatusRow | None = None
        self._wait_note = ""

    def _unbound_note(self) -> None:
        """Log once that the settings are not bound: with no cadence the node cannot fire a run event."""
        if not self._noted:
            self._noted = True
            logging.getLogger(__name__).error(
                "%s: the rollout settings are not bound; no run will fire", NODE_NAME
            )

    def _event(
        self,
        request: ModelRuntimeTick,
        outcome: Literal["completed", "failed"],
        detail: str,
    ) -> ModelScheduleRunEvent:
        assert self._gate is not None
        return self._gate.run_event(
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=self._clock(),
            outcome=outcome,
            detail=detail,
        )

    def _row(
        self,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        verdict: EnumRolloutVerdict,
        detail: str,
    ) -> ModelRolloutStatusRow:
        return ModelRolloutStatusRow(
            namespace=overlay.namespace,
            from_tag=roll.from_tag,
            to_tag=roll.to_tag,
            verdict=verdict,
            at=self._clock(),
            detail=detail,
        )

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        overlay = self._settings
        if overlay is None or self._gate is None:
            self._unbound_note()
            return None
        now = request.now.astimezone(UTC)
        if not self._gate.due(now):
            return None
        self._gate.mark(now)
        ports = self._ports
        if ports is None:
            return self._event(
                request, "failed", "the rollout ports are not bound: nothing was read"
            )
        watch_failure = self._watch_pins(ports, overlay, now)
        self._run_row = None
        self._wait_note = ""
        event = self._rollout(request, ports, overlay, now)
        # After the roll, so the row names what still runs and not what this run is about to replace.
        runtime_failure = self._watch_runtime_lag(ports, overlay, now)
        for problem in (
            watch_failure,
            runtime_failure,
            self._alarm(ports, overlay, now),
        ):
            if problem:
                event = event.model_copy(
                    update={
                        "outcome": "failed",
                        "detail": f"{event.detail}; {problem}",
                    }
                )
        return event

    def _alarm(
        self, ports: LabRolloutPorts, overlay: ModelLabRolloutSettings, now: datetime
    ) -> str:
        """Hand this run's roll row to the failed-roll alarm; return why it could not do its work, if anything."""
        if ports.alarm is None:
            return ""
        try:
            result = ports.alarm.handle(
                ModelFailedRollAlarmRequest(
                    namespace=overlay.namespace, row=self._run_row, at=now
                )
            )
        except Exception as exc:
            return f"the failed-roll alarm could not run: {type(exc).__name__}"
        return result.problem

    def _send_row(self, row: ModelRolloutStatusRow) -> None:
        """Write the roll's row, keeping it for the alarm whether or not the write lands."""
        assert self._ports is not None
        self._run_row = row
        self._ports.status.write(row)

    def _watch_pins(
        self,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        now: datetime,
    ) -> str:
        """Read every watched CronJob once and raise the old-pin and merged-not-running alarms; return what could not
        be read or written, if anything."""
        if ports.pins is None:
            return ""
        pins: list[ModelCronJobPin] = []
        unread: list[str] = []
        for namespace in overlay.pin_namespaces:
            try:
                pins.extend(ports.pins.read_pins(namespace))
            except Exception as exc:
                unread.append(f"{namespace} ({type(exc).__name__})")
        failures = (
            self._watch_old_pins(ports, overlay, now, pins, unread),
            self._watch_merged_lag(ports, overlay, now, pins, unread),
        )
        return "; ".join(failure for failure in failures if failure)

    def _watch_old_pins(
        self,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        now: datetime,
        pins: list[ModelCronJobPin],
        unread: list[str],
    ) -> str:
        """Raise the one alarm naming every old CronJob pin."""
        limit = timedelta(hours=overlay.max_age_hours)
        old: dict[str, str] = {}
        for pin in pins:
            age = pin_age(pin.tag, now)
            if age is None or age <= limit:
                continue
            name = f"{pin.namespace}/{pin.cronjob} {pin.image.rsplit('/', 1)[-1]}:{pin.tag}"
            old[name] = f"{name} ({int(age.total_seconds() // 3600)} h)"
        failure = f"CronJob pins unread in {', '.join(unread)}" if unread else ""
        names = tuple(sorted(old))
        if not names:
            if not unread:
                self._keep_pin_alarm(ports, None)
            return failure
        last = self._last_pin_alarm(ports)
        repeat = timedelta(seconds=overlay.pin_alarm_repeat_seconds)
        if last is not None and last.pins == names and now - last.raised_at < repeat:
            return failure
        detail = (
            f"{len(old)} CronJob pins older than {overlay.max_age_hours} h: "
            + ", ".join(old[name] for name in names)
        )
        if unread:
            detail += f"; {failure}"
        try:
            ports.status.write(
                ModelRolloutStatusRow(
                    namespace=",".join(overlay.pin_namespaces),
                    from_tag="pinned",
                    to_tag="none",
                    verdict=EnumRolloutVerdict.STALE_PINS,
                    at=self._clock(),
                    detail=detail,
                )
            )
        except Exception as exc:
            unwritten = f"the old-pin alarm was not written: {type(exc).__name__}"
            return f"{failure}; {unwritten}" if failure else unwritten
        self._keep_pin_alarm(ports, ModelPinAlarm(pins=names, raised_at=now))
        return failure

    def _watch_merged_lag(
        self,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        now: datetime,
        pins: list[ModelCronJobPin],
        unread_namespaces: list[str],
    ) -> str:
        """Raise the one alarm naming every CronJob that lacks an old enough merged change, or could not be read."""
        if ports.image_commits is None or ports.history is None:
            return ""
        limit = timedelta(hours=overlay.merged_not_running_max_age_hours)
        cronjobs: dict[str, list[ModelCronJobPin]] = {}
        for pin in pins:
            cronjobs.setdefault(f"{pin.namespace}/{pin.cronjob}", []).append(pin)
        late: dict[str, str] = {}
        unread: dict[str, str] = {}
        commits: dict[tuple[str, str], str] = {}
        for name, held in sorted(cronjobs.items()):
            running = [pin for pin in held if pin.nodes]
            if not running:
                unread[name] = "its command names no omnimarket node"
                continue
            oldest: tuple[str, ModelMergedChange] | None = None
            for pin in running:
                try:
                    key = (pin.image, pin.tag)
                    if key not in commits:
                        commits[key] = ports.image_commits.read_commit(*key)
                    for node in pin.nodes:
                        change = ports.history.oldest_missing(commits[key], node)
                        if change is not None and (
                            oldest is None or change.merged_at < oldest[1].merged_at
                        ):
                            oldest = (node, change)
                except Exception as exc:
                    unread[name] = f"{type(exc).__name__}{self._named(exc)}"
            if oldest is None:
                continue
            node, change = oldest
            age = now - change.merged_at
            if age <= limit:
                continue
            subject = change.subject.replace("|", "/")[:80]
            late[f"{name}@{change.sha}"] = (
                f'{name} {node} lacks {change.sha[:10]} "{subject}"'
                f" merged {int(age.total_seconds() // 3600)} h ago"
            )
        keys = tuple(sorted([*late, *(f"{name}:unread" for name in unread)]))
        if not keys:
            if not unread_namespaces:
                self._keep_lag_alarm(ports, None)
            return ""
        last = self._last_lag_alarm(ports)
        repeat = timedelta(seconds=overlay.pin_alarm_repeat_seconds)
        if last is not None and last.pins == keys and now - last.raised_at < repeat:
            return ""
        parts: list[str] = []
        if late:
            parts.append(
                f"{len(late)} CronJobs lack a merged change older than"
                f" {overlay.merged_not_running_max_age_hours} h: "
                + ", ".join(late[key] for key in sorted(late))
            )
        if unread:
            parts.append(
                f"{len(unread)} CronJobs unread: "
                + ", ".join(
                    f"{name} unread ({why})" for name, why in sorted(unread.items())
                )
            )
        if unread_namespaces:
            parts.append(f"CronJobs unread in {', '.join(unread_namespaces)}")
        try:
            ports.status.write(
                ModelRolloutStatusRow(
                    namespace=",".join(overlay.pin_namespaces),
                    from_tag="running",
                    to_tag="none",
                    verdict=EnumRolloutVerdict.MERGED_NOT_RUNNING,
                    at=self._clock(),
                    detail="; ".join(parts),
                )
            )
        except Exception as exc:
            return f"the merged-not-running alarm was not written: {type(exc).__name__}"
        self._keep_lag_alarm(ports, ModelPinAlarm(pins=keys, raised_at=now))
        return ""

    def _watch_runtime_lag(
        self,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        now: datetime,
    ) -> str:
        """Raise the row for a runtime Deployment that lacks an old enough merged runtime change; return why the
        row could not be written, if anything."""
        hours = overlay.runtime_merged_not_running_max_age_hours
        if hours is None or ports.image_commits is None or ports.history is None:
            return ""
        name = overlay.runtime_deployment
        tag = ""
        try:
            running = next(
                (
                    held
                    for held in ports.workloads.read_runtime_containers(
                        overlay.namespace
                    )
                    if held.kind == "Deployment" and held.name == name
                ),
                None,
            )
            if running is None:
                # A namespace that runs no such Deployment on the runtime image has nothing that can lag.
                return ""
            tag = running.tag
            commit = ports.image_commits.read_commit(running.image, tag)
            missing = ports.history.missing_under(commit, overlay.runtime_paths)
        except Exception as exc:
            key = f"{name}:{tag}:unread"
            detail = f"Deployment {name} unread at tag {tag or 'unknown'}: {type(exc).__name__}{self._named(exc)}"
        else:
            pin = self._read_pin(ports)
            if pin is not None and pin.tag == tag:
                missing = tuple(c for c in missing if c.merged_at > pin.pinned_at)
            if not missing or now - missing[0].merged_at <= timedelta(hours=hours):
                self._keep_runtime_lag_alarm(ports, None)
                return ""
            oldest, newest = missing[0], missing[-1]
            key = f"{name}:{tag}:{oldest.sha}"
            subject = newest.subject.replace("|", "/")[:80]
            detail = (
                f"Deployment {name} still runs {tag}; it lacks {len(missing)} merged runtime changes,"
                f" the oldest older than {hours} h (merged {int((now - oldest.merged_at).total_seconds() // 3600)} h ago);"
                f' newest {newest.sha[:10]} "{subject}"{self._wait_note}'
            )
        last = self._last_runtime_lag_alarm(ports)
        repeat = timedelta(seconds=overlay.pin_alarm_repeat_seconds)
        if last is not None and last.pins == (key,) and now - last.raised_at < repeat:
            return ""
        try:
            ports.status.write(
                ModelRolloutStatusRow(
                    namespace=overlay.namespace,
                    from_tag=tag or "unknown",
                    to_tag="none",
                    verdict=EnumRolloutVerdict.MERGED_NOT_RUNNING,
                    at=self._clock(),
                    detail=detail,
                )
            )
        except Exception as exc:
            return f"the runtime merged-not-running row was not written: {type(exc).__name__}"
        self._keep_runtime_lag_alarm(ports, ModelPinAlarm(pins=(key,), raised_at=now))
        return ""

    def _read_pin(self, ports: LabRolloutPorts) -> ModelLabBranchPin | None:
        if ports.pin is None:
            return None
        try:
            return ports.pin.read()
        except Exception:
            return None

    def _last_runtime_lag_alarm(self, ports: LabRolloutPorts) -> ModelPinAlarm | None:
        if ports.runtime_lag_alarm is None:
            return self._runtime_lag_alarm
        try:
            return ports.runtime_lag_alarm.read()
        except Exception:
            return None

    def _keep_runtime_lag_alarm(
        self, ports: LabRolloutPorts, alarm: ModelPinAlarm | None
    ) -> None:
        if ports.runtime_lag_alarm is None:
            self._runtime_lag_alarm = alarm
            return
        try:
            ports.runtime_lag_alarm.write(alarm)
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the runtime merged-not-running alarm could not be kept; the next run may raise it again",
                NODE_NAME,
            )

    def _last_lag_alarm(self, ports: LabRolloutPorts) -> ModelPinAlarm | None:
        if ports.lag_alarm is None:
            return self._lag_alarm
        try:
            return ports.lag_alarm.read()
        except Exception:
            return None

    def _keep_lag_alarm(
        self, ports: LabRolloutPorts, alarm: ModelPinAlarm | None
    ) -> None:
        if ports.lag_alarm is None:
            self._lag_alarm = alarm
            return
        try:
            ports.lag_alarm.write(alarm)
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the merged-not-running alarm could not be kept; the next run may raise it again",
                NODE_NAME,
            )

    def _last_pin_alarm(self, ports: LabRolloutPorts) -> ModelPinAlarm | None:
        if ports.pin_alarm is None:
            return self._pin_alarm
        try:
            return ports.pin_alarm.read()
        except Exception:
            return None

    def _keep_pin_alarm(
        self, ports: LabRolloutPorts, alarm: ModelPinAlarm | None
    ) -> None:
        if ports.pin_alarm is None:
            self._pin_alarm = alarm
            return
        try:
            ports.pin_alarm.write(alarm)
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the old-pin alarm could not be kept; the next run may raise it again",
                NODE_NAME,
            )

    def _factory_image(
        self, ports: LabRolloutPorts, namespace: str
    ) -> tuple[str | None, str]:
        """The factory image to pass to the apply and the note for the roll's row; no note for a follower."""
        if ports.factory is None or ports.follows is not None:
            return None, ""
        try:
            proven = None if ports.proven is None else ports.proven.read()
            if proven is None or proven.namespace != namespace:
                return (
                    None,
                    "no proven build is recorded, so no factory image was passed",
                )
            return ports.factory.resolve(proven.tag)
        except Exception as exc:
            return (
                None,
                f"the factory image could not be resolved: {type(exc).__name__}",
            )

    def _rollout(
        self,
        request: ModelRuntimeTick,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        now: datetime,
    ) -> ModelScheduleRunEvent:
        """The roll of one due run: the branch pin, the reads, the decision, the apply and its check."""
        pinned = self._branch_pin(ports, now)
        if pinned is not None:
            # A branch deploy replaces what the paused roll was applying.
            self._drop_pause(ports)
            return self._event(
                request,
                "completed",
                f"no roll; branch pin {pinned.tag} holds {pinned.namespace} until"
                f" {pinned.until.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}",
            )
        holds: tuple[ModelLabMemberHold, ...] = ()
        scheduled = ports.scheduled
        if scheduled is not None:
            try:
                holds = scheduled.holds.load(now)
            except (OSError, ValueError) as exc:
                detail = f"the member hold record could not be read: {type(exc).__name__}; nothing was changed"
                if not self._write_unrolled(overlay, detail):
                    detail += "; no STATUS row written"
                return self._event(request, "failed", detail)
        try:
            tags = ports.registry.read_tags()
        except Exception as exc:
            return self._failed_read(
                request, overlay, "registry", type(exc).__name__, now
            )
        if ports.follows is not None:
            followed = self._admissible(ports.follows, tags)
            if isinstance(followed, str):
                return self._event(
                    request, "failed", f"no roll; {followed}; nothing was changed"
                )
            tags = followed
        try:
            images = ports.workloads.read_images(overlay.namespace)
        except Exception as exc:
            return self._failed_read(
                request, overlay, "workloads", type(exc).__name__, now
            )
        decision = decide_lab_rollout(
            ModelLabRolloutDecisionRequest(
                registry_tags=tags,
                workload_images=images,
                now=now,
                namespace=overlay.namespace,
                max_age_hours=overlay.max_age_hours,
            )
        )
        try:
            waiting = self._roll_wait(ports, overlay, now, decision.newest_tag)
        except (OSError, ValueError) as exc:
            detail = f"the roll hold record could not be read: {type(exc).__name__}; nothing was changed"
            if not self._write_unrolled(overlay, detail):
                detail += "; no STATUS row written"
            return self._event(request, "failed", detail)
        try:
            pause = None if scheduled is None else scheduled.pause.read()
        except (OSError, ValueError) as exc:
            detail = f"the pause record could not be read: {type(exc).__name__}; nothing was changed"
            if not self._write_unrolled(overlay, detail):
                detail += "; no STATUS row written"
            return self._event(request, "failed", detail)
        if (
            scheduled is not None
            and pause is not None
            and scheduled.pause.superseded(pause, tags, images)
        ):
            self._drop_pause(ports)
            pause = None
        unread = False
        if scheduled is not None and pause is not None:
            # Read before anything that only delays a roll: the way back of a failed runtime does not wait for one.
            failed = scheduled.pause.failed_runtimes(overlay.namespace)
            cause: str | None
            if failed:
                cause = (
                    f"a runtime failed while the roll was paused: {', '.join(failed)}"
                )
            else:
                cause = scheduled.pause.overdue(pause, now)
            if cause is not None:
                barred = waiting or scheduled.gate.unkept_holds(holds)
                return self._back_from_pause(
                    request, ports, overlay, pause, cause, barred
                )
            unread = failed is None
        if waiting is not None:
            self._wait_note = f"; {waiting}"
            alarms = (
                f"; alarms={len(decision.alarms)} newest={decision.newest_tag}"
                if decision.alarms
                else ""
            )
            return self._waits(
                request,
                f"{waiting}{alarms}",
                pause,
                unread=unread,
                alarmed=bool(alarms),
            )
        if pause is None:
            roll = decision.roll
        elif (
            decision.newest_tag is not None and decision.newest_tag != pause.roll.to_tag
        ):
            roll = ModelRoll(
                namespace=pause.roll.namespace,
                from_tag=pause.roll.from_tag,
                to_tag=decision.newest_tag,
            )
        else:
            roll = pause.roll
        held = self._read_hold(ports)
        if held is not None and roll != held:
            self._write_hold(ports, None)
        if roll is not None and roll == held:
            return self._event(
                request,
                "failed",
                f"no roll; {roll.from_tag} -> {roll.to_tag} was applied and is held until a newer build lands:"
                f" its check failed, or workloads on {roll.from_tag} sit outside the overlay",
            )
        if roll is None:
            if decision.alarms:
                return self._event(
                    request,
                    "failed",
                    f"no roll; alarms={len(decision.alarms)} newest={decision.newest_tag}",
                )
            return self._event(
                request, "completed", f"no roll; newest={decision.newest_tag}"
            )
        day = None
        if scheduled is not None:
            gate = scheduled.gate.handle(
                ModelLabRollGateRequest(
                    namespace=overlay.namespace, now=now, holds=holds
                )
            )
            if gate.day is None:
                self._wait_note = f"; {gate.reason}"
                if not gate.failed:
                    return self._waits(request, gate.reason, pause, unread=unread)
                detail = f"no roll; {gate.reason}; nothing was changed"
                if not self._write_row(
                    overlay, roll, EnumRolloutVerdict.FAILED, detail
                ):
                    detail += "; the STATUS row was not written"
                return self._event(request, "failed", detail)
            day = gate.day
        try:
            # A paused roll left Deployments mid-way, which is not Ready until the apply finishes them.
            readiness = (
                ()
                if pause is not None
                else ports.workloads.read_readiness(overlay.namespace)
            )
        except Exception as exc:
            return self._failed_read(
                request, overlay, "workloads' readiness", type(exc).__name__, now
            )
        unready = next((d for d in readiness if not d.is_ready), None)
        if unready is not None:
            # The apply waits on every Deployment and would exit 1 on this one; a rollback would run the same apply
            # with the old tag. Nothing is applied and nothing is rolled back, so the namespace is left as it is.
            detail = (
                f"the roll to {roll.to_tag} was not applied: Deployment {unready.name}"
                f" is not Ready ({unready.reason}); nothing was changed"
            )
            if not self._write_row(overlay, roll, EnumRolloutVerdict.FAILED, detail):
                detail += "; the STATUS row was not written"
            return self._event(request, "failed", detail)
        waits = self._wait_for_backup(request, ports, overlay, roll, now)
        if waits is not None:
            return waits
        factory_image, factory_note = self._factory_image(ports, overlay.namespace)
        if scheduled is not None and day is not None:
            try:
                scheduled.day.write(ModelLabRollDay(day=day, started_at=self._clock()))
            except OSError as exc:
                return self._event(
                    request,
                    "failed",
                    f"no roll; the day's start could not be recorded: {type(exc).__name__}; nothing was changed",
                )
        try:
            if scheduled is not None and pause is not None:
                scheduled.applier.apply(roll, factory_image, resume=True)
            elif factory_image is None:
                ports.applier.apply(roll)
            else:
                ports.applier.apply(roll, factory_image=factory_image)
        except LabRolloutBundleMissingError as exc:
            # Raised while the images are resolved, before the apply command runs: nothing changed, so
            # there is nothing to roll back.
            self._release_day(scheduled)
            return self._refused_untouched(request, overlay, roll, exc)
        except Exception as exc:
            if self._refused_before_change(exc):
                self._release_day(scheduled)
                return self._refused_untouched(request, overlay, roll, exc)
            cause = (
                f"the roll was refused at step apply: {type(exc).__name__}{self._named(exc)}"
                + (f"; {factory_note}" if factory_note else "")
            )
            if isinstance(exc, LabRolloutCommandError):
                paused = self._paused_or_back(
                    request,
                    ports,
                    ModelLabRollPauseRequest(
                        namespace=overlay.namespace, apply_error=str(exc)
                    ),
                    overlay,
                    roll,
                    pause,
                    now,
                    cause,
                    hold=False,
                )
                if paused is not None:
                    return paused
            self._drop_pause(ports)
            return self._rolled_back(
                request, overlay, roll, EnumRolloutVerdict.FAILED, cause
            )
        try:
            check = ports.check.check(overlay.namespace)
        except Exception as exc:
            self._drop_pause(ports)
            return self._rolled_back(
                request,
                overlay,
                roll,
                EnumRolloutVerdict.ROLLED_BACK,
                f"the check could not run at step check: {type(exc).__name__}{self._named(exc)}"
                + (f"; {factory_note}" if factory_note else ""),
            )
        if not (check.signin_ok and check.answer_ok):
            failing = ", ".join(
                name
                for name, ok in (
                    ("sign-in", check.signin_ok),
                    ("answer", check.answer_ok),
                )
                if not ok
            )
            reason = (
                f"check failed: signin_ok={check.signin_ok} answer_ok={check.answer_ok};"
                f" failing step: {failing}; "
                + (
                    f"detail: {check.detail}"
                    if check.detail
                    else "the check gave no detail"
                )
                + (f"; {factory_note}" if factory_note else "")
            )
            paused = self._paused_or_back(
                request,
                ports,
                ModelLabRollPauseRequest(
                    namespace=overlay.namespace, check_detail=check.detail
                ),
                overlay,
                roll,
                pause,
                now,
                reason,
                hold=True,
            )
            if paused is not None:
                return paused
            self._drop_pause(ports)
            return self._rolled_back(
                request,
                overlay,
                roll,
                EnumRolloutVerdict.ROLLED_BACK,
                reason,
                hold=True,
            )
        self._drop_pause(ports)
        self._record_proven(ports, overlay.namespace, roll.to_tag)
        detail = f"rolled {roll.from_tag} -> {roll.to_tag}"
        if factory_note:
            detail = f"{detail}; {factory_note}"
        for held_member in holds:
            until = held_member.expires_at.astimezone(UTC).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            detail = f"{detail}; kept {held_member.member} held by {held_member.owner} until {until}"
        writer_note, writer_moved = self._move_record_writer(ports, overlay, roll)
        if writer_note:
            detail = f"{detail}; {writer_note}"
        if not writer_moved:
            wrote = self._write_row(overlay, roll, EnumRolloutVerdict.FAILED, detail)
            return self._event(
                request,
                "failed",
                detail if wrote else f"{detail}; no STATUS row written",
            )
        if self._left_behind(overlay, roll, tags, now):
            self._write_hold(ports, roll)
            detail = (
                f"{detail}; workloads still run {roll.from_tag}, outside the overlay,"
                " so the roll is not applied again"
            )
            wrote = self._write_row(overlay, roll, EnumRolloutVerdict.FAILED, detail)
            return self._event(
                request,
                "failed",
                detail if wrote else f"{detail}; no STATUS row written",
            )
        try:
            self._send_row(self._row(overlay, roll, EnumRolloutVerdict.ROLLED, detail))
        except Exception as exc:
            return self._event(
                request,
                "failed",
                f"{detail}; the STATUS row was not written: {type(exc).__name__}",
            )
        return self._event(request, "completed", detail)

    def _wait_for_backup(
        self,
        request: ModelRuntimeTick,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        now: datetime,
    ) -> ModelScheduleRunEvent | None:
        """``None`` when the roll may apply; else the run event of a roll that waits for a restored backup."""
        if ports.backup_gate is None:
            return None
        try:
            result = ports.backup_gate.handle(
                ModelSchemaBackupRequest(
                    namespace=overlay.namespace,
                    from_tag=roll.from_tag,
                    to_tag=roll.to_tag,
                    at=now,
                )
            )
        except Exception as exc:
            result = ModelSchemaBackupResult(
                missing=(f"the backup check could not run ({type(exc).__name__})",),
                unreadable=True,
            )
        if not result.missing:
            self._keep_backup_alarm(ports, None)
            return None
        detail = (
            f"the roll to {roll.to_tag} waits for a restored database backup:"
            f" missing {'; '.join(result.missing)};"
            f" new schema steps: {'; '.join(result.new_steps) or 'unknown'};"
            " nothing was changed"
        ).replace("|", "/")
        self._wait_note = "; the roll waits for a restored database backup"
        failed = result.unreadable
        cause = (now.date().isoformat(), *result.missing)
        last = self._last_backup_alarm(ports)
        if last is None or last.pins != cause:
            try:
                ports.status.write(
                    self._row(overlay, roll, EnumRolloutVerdict.HELD, detail)
                )
            except Exception as exc:
                failed = True
                detail += f"; the STATUS row was not written: {type(exc).__name__}"
            else:
                self._keep_backup_alarm(ports, ModelPinAlarm(pins=cause, raised_at=now))
        return self._event(request, "failed" if failed else "completed", detail)

    def _last_backup_alarm(self, ports: LabRolloutPorts) -> ModelPinAlarm | None:
        if ports.backup_alarm is None:
            return self._backup_alarm
        try:
            return ports.backup_alarm.read()
        except Exception:
            return None

    def _keep_backup_alarm(
        self, ports: LabRolloutPorts, alarm: ModelPinAlarm | None
    ) -> None:
        if ports.backup_alarm is None:
            self._backup_alarm = alarm
            return
        try:
            ports.backup_alarm.write(alarm)
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the backup wait could not be kept; the next run may write its row again",
                NODE_NAME,
            )

    def _move_record_writer(
        self,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
    ) -> tuple[str, bool]:
        """What the record writer's move did, and False when it failed; it runs after every other step of the roll."""
        if ports.scheduled is None:
            return "", True
        writer = ports.scheduled.writer
        try:
            request = ModelRecordWriterMoveRequest(
                namespace=overlay.namespace, tag=roll.to_tag
            )
            return writer.handle(request).note, True
        except Exception as exc:
            return (
                f"the record writer {writer.name} did not move:"
                f" {type(exc).__name__}{self._named(exc)}",
                False,
            )

    @staticmethod
    def _release_day(scheduled: ProtocolScheduledRoll | None) -> None:
        """An apply that changed nothing gives the day's start back, so the next due run may start (AC92)."""
        if scheduled is not None:
            scheduled.day.write(None)

    @staticmethod
    def _refused_before_change(exc: Exception) -> bool:
        """True when the apply command's own words say it refused before its first change (OMN-28116)."""
        if not isinstance(exc, LabRolloutCommandError):
            return False
        contract = yaml.safe_load(
            resources.files(f"omnimarket.nodes.{NODE_NAME}")
            .joinpath("contract.yaml")
            .read_text()
        )
        pattern = contract["config"]["apply_refused_before_change"]["error_pattern"]
        return re.search(pattern, str(exc)) is not None

    def _refused_untouched(
        self,
        request: ModelRuntimeTick,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        exc: Exception,
    ) -> ModelScheduleRunEvent:
        """Write the row of an apply that changed nothing: no roll back and no hold, so the next due run tries again."""
        detail = f"the roll to {roll.to_tag} was refused before it applied: {exc}; nothing was changed"
        if not self._write_row(overlay, roll, EnumRolloutVerdict.FAILED, detail):
            detail += "; the STATUS row was not written"
        return self._event(request, "failed", detail)

    @staticmethod
    def _admissible(
        follows: ProtocolProvenBuild, tags: tuple[str, ...]
    ) -> tuple[str, ...] | str:
        """The tags up to the followed namespace's proven build, or why there is no candidate."""
        proven = follows.read()
        if proven is None:
            return "no proven build is recorded for the namespace this one follows"
        limit = build_time(proven.tag)
        if limit is None or proven.tag not in tags:
            return f"the registry does not list the proven build {proven.tag}"
        return tuple(
            tag
            for tag in tags
            if tag == proven.tag
            or ((built := build_time(tag)) is not None and built < limit)
        )

    def _record_proven(self, ports: LabRolloutPorts, namespace: str, tag: str) -> None:
        if ports.proven is None:
            return
        try:
            ports.proven.write(
                ModelProvenBuild(namespace=namespace, tag=tag, proven_at=self._clock())
            )
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the proven build %s could not be recorded; a namespace that follows this one keeps its build",
                NODE_NAME,
                tag,
            )

    def _branch_pin(
        self, ports: LabRolloutPorts, now: datetime
    ) -> ModelLabBranchPin | None:
        """The branch pin in force, or ``None``; a lapsed pin is removed so this run rolls to the newest merge build (OMN-27589)."""
        if ports.pin is None:
            return None
        try:
            pin = ports.pin.read()
        except Exception:
            return None
        if pin is None:
            return None
        if pin.until.astimezone(UTC) > now:
            return pin
        try:
            ports.pin.write(None)
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the lapsed branch pin %s could not be removed", NODE_NAME, pin.tag
            )
        return None

    def _roll_wait(
        self,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        now: datetime,
        newest_tag: str | None,
    ) -> str | None:
        """The roll hold still in force, in words, or ``None``; a hold that has ended is removed.

        A newest build that cannot be compared with the awaited commit keeps the hold, which its expiry ends.
        """
        if ports.wait is None:
            return None
        wait = ports.wait.read()
        if wait is None:
            return None
        unread = ""
        ended = wait.expires_at <= now
        if not ended:
            try:
                ended = self._newest_holds(ports, overlay, newest_tag, wait.commit)
            except Exception as exc:
                unread = (
                    f"; newest build unread: {type(exc).__name__}{self._named(exc)}"
                )
        if not ended:
            until = wait.expires_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            return f"roll hold by {wait.owner} waits for {wait.commit[:10]} until {until}{unread}"
        try:
            ports.wait.clear()
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the ended roll hold of %s could not be removed",
                NODE_NAME,
                wait.owner,
            )
        return None

    def _newest_holds(
        self,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        newest_tag: str | None,
        commit: str,
    ) -> bool:
        """True when the newest build of the runtime image holds ``commit``; raises when that cannot be told."""
        if newest_tag is None or ports.image_commits is None or ports.history is None:
            raise LookupError("no newest build or no reader of its commit")
        image = next(
            (
                held.image
                for held in ports.workloads.read_runtime_containers(overlay.namespace)
                if held.kind == "Deployment" and held.name == overlay.runtime_deployment
            ),
            None,
        )
        if image is None:
            raise LookupError("no runtime Deployment names the image")
        return ports.history.holds(
            ports.image_commits.read_commit(image, newest_tag), commit
        )

    def _read_hold(self, ports: LabRolloutPorts) -> ModelRoll | None:
        """The held roll: the port's when a run keeps one between processes, else this handler's own."""
        if ports.hold is None:
            return self._held
        try:
            return ports.hold.read()
        except Exception:
            return None

    def _write_hold(self, ports: LabRolloutPorts, roll: ModelRoll | None) -> None:
        if ports.hold is None:
            self._held = roll
            return
        try:
            ports.hold.write(roll)
        except Exception:
            logging.getLogger(__name__).error(
                "%s: the held roll could not be kept; the next run may apply it again",
                NODE_NAME,
            )

    @staticmethod
    def _drop_pause(ports: LabRolloutPorts) -> None:
        if ports.scheduled is not None:
            ports.scheduled.pause.write(None)

    def _waits(
        self,
        request: ModelRuntimeTick,
        reason: str,
        pause: ModelLabRollPause | None,
        *,
        unread: bool,
        alarmed: bool = False,
    ) -> ModelScheduleRunEvent:
        """A run that only waits; a paused roll is named, and is not left unseen when unreadable."""
        detail = f"no roll; {reason}"
        if pause is not None:
            since = pause.paused_at.astimezone(UTC)
            detail += f"; the roll to {pause.roll.to_tag} is paused since {since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            if unread:
                detail += "; the runtimes could not be read"
            alarmed = alarmed or unread
        return self._event(request, "failed" if alarmed else "completed", detail)

    def _back_from_pause(
        self,
        request: ModelRuntimeTick,
        ports: LabRolloutPorts,
        overlay: ModelLabRolloutSettings,
        pause: ModelLabRollPause,
        cause: str,
        barred: str | None,
    ) -> ModelScheduleRunEvent:
        """The way back of a paused roll; a hold that forbids an apply is named instead."""
        if barred is not None:
            detail = f"no way back; {barred}; {cause}; nothing was applied"
            if not self._write_row(
                overlay, pause.roll, EnumRolloutVerdict.FAILED, detail
            ):
                detail += "; the STATUS row was not written"
            return self._event(request, "failed", detail)
        self._drop_pause(ports)
        return self._rolled_back(
            request,
            overlay,
            pause.roll,
            EnumRolloutVerdict.ROLLED_BACK,
            cause,
            hold=True,
        )

    def _paused_or_back(
        self,
        request: ModelRuntimeTick,
        ports: LabRolloutPorts,
        stop: ModelLabRollPauseRequest,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        pause: ModelLabRollPause | None,
        now: datetime,
        cause: str,
        *,
        hold: bool,
    ) -> ModelScheduleRunEvent | None:
        """A wait ran out: the way back when a runtime failed, else a recorded pause the next run goes on from.

        ``None`` when the stop was not a wait that ran out, or the run keeps no records to go on from.
        """
        scheduled = ports.scheduled
        if scheduled is None:
            return None
        judged = scheduled.pause.judge(stop)
        if not judged.waited:
            return None
        if judged.failed:
            self._drop_pause(ports)
            return self._rolled_back(
                request,
                overlay,
                roll,
                EnumRolloutVerdict.ROLLED_BACK,
                f"{cause}; failed runtimes: {', '.join(judged.failed)}",
                hold=hold,
            )
        since = now if pause is None else pause.paused_at
        kept = scheduled.pause.write(ModelLabRollPause(roll=roll, paused_at=since))
        # The next due run may go on today: this start did not finish the day's roll.
        self._release_day(scheduled)
        detail = (
            f"the roll to {roll.to_tag} is paused: a rollout wait ran out and "
            + (
                "the runtimes could not be read"
                if judged.failed is None
                else "no runtime has failed"
            )
            + "; no way back, the next run goes on"
        )
        if not kept:
            detail += "; the pause record could not be written"
        detail += f"; {cause}"
        alarmed = judged.failed is None or not kept
        if not self._write_row(overlay, roll, EnumRolloutVerdict.PAUSED, detail):
            detail += "; the STATUS row was not written"
            alarmed = True
        return self._event(request, "failed" if alarmed else "completed", detail)

    def _left_behind(
        self,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        tags: tuple[str, ...],
        now: datetime,
    ) -> bool:
        """True when the namespace, read again after the apply, still asks for the very roll just applied.

        A workload the roll did not move keeps the oldest tag, so the decision returns the same roll on every
        tick. A workload that moved to its own repository's newest tag changes the roll's from-tag, so it is not this.
        An unreadable namespace is not a finding.
        """
        assert self._ports is not None
        try:
            images = self._ports.workloads.read_images(overlay.namespace)
        except Exception:
            return False
        again = decide_lab_rollout(
            ModelLabRolloutDecisionRequest(
                registry_tags=tags,
                workload_images=images,
                now=now,
                namespace=overlay.namespace,
                max_age_hours=overlay.max_age_hours,
            )
        )
        return again.roll == roll

    def _write_row(
        self,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        verdict: EnumRolloutVerdict,
        detail: str,
    ) -> bool:
        try:
            self._send_row(self._row(overlay, roll, verdict, detail))
        except Exception:
            return False
        return True

    @staticmethod
    def _named(exc: Exception) -> str:
        """The key a config error names or the command a command error ran, how it exited and the lines that name its failure.

        One line, no pipe, redacted and bounded by the contract's ``failure_record`` block (OMN-28135); never a value.
        """
        if not isinstance(exc, LabRolloutConfigError | LabRolloutCommandError):
            return ""
        named = failure_summary(str(exc))
        return f" ({named})" if named else ""

    def _failed_read(
        self,
        request: ModelRuntimeTick,
        overlay: ModelLabRolloutSettings,
        source: str,
        error: str,
        now: datetime,
    ) -> ModelScheduleRunEvent:
        detail = f"the {source} could not be read: {error}"
        wrote = self._write_unrolled(overlay, detail)
        return self._event(
            request, "failed", detail if wrote else f"{detail}; no STATUS row written"
        )

    def _write_unrolled(self, overlay: ModelLabRolloutSettings, detail: str) -> bool:
        try:
            self._send_row(
                ModelRolloutStatusRow(
                    namespace=overlay.namespace,
                    from_tag="unknown",
                    to_tag="unknown",
                    verdict=EnumRolloutVerdict.FAILED,
                    at=self._clock(),
                    detail=detail,
                )
            )
        except Exception:
            return False
        return True

    def _rolled_back(
        self,
        request: ModelRuntimeTick,
        overlay: ModelLabRolloutSettings,
        roll: ModelRoll,
        verdict: EnumRolloutVerdict,
        cause: str,
        *,
        hold: bool = False,
    ) -> ModelScheduleRunEvent:
        """Roll back, write the one row and, when the roll's own check failed, hold the roll.

        A roll whose check failed would fail the same check on the next tick, so it is not applied again until a newer
        build changes the roll: re-applying it every tick restarted every workload in the namespace each time.
        """
        assert self._ports is not None
        if hold:
            self._write_hold(self._ports, roll)
        try:
            self._ports.applier.roll_back(roll)
            detail = f"{cause}; rolled back to {roll.from_tag}"
        except Exception as exc:
            verdict = EnumRolloutVerdict.FAILED
            detail = (
                f"{cause}; the rollback failed: {type(exc).__name__}{self._named(exc)}"
            )
        try:
            self._send_row(self._row(overlay, roll, verdict, detail))
        except Exception as exc:
            detail += f"; the STATUS row was not written: {type(exc).__name__}"
        return self._event(request, "failed", detail)


__all__: list[str] = ["HandlerLabRolloutScheduled"]
