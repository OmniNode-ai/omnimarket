# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerHostDiskDecision: what each host evicts and when it alarms, as a pure function (OMN-23866).

Definition-B compute: ``handle(request: ModelHostDiskDecisionRequest) -> ModelHostDiskDecision``. No clock
(``now`` is an input), no I/O, no value of policy in this file.

Rules, each tied to a reason the command names:

* ``age_past_keep_days``: an entry group whose newest use is older than the class's keep window and that no live
  lane holds.
* ``host_under_floor``: while the host's free space on its policy volume is under its floor, the class's shorter
  ``pressure_keep_days`` window applies instead.
* ``class_over_cap``: a class larger than its cap, after the above, loses its oldest unheld entry groups until it is
  under the cap; a class with no per-entry age (docker) is pruned to the cap by the effect. Stopped containers and
  volumes are the exception: no command is ever made for them.

The newest revision of every package is never a target, and a group any lane holds is never a target. A stale
reading decides no command: it raises ``stale_reading`` instead, as a missing one raises ``missing_reading``.

With ``policy.fill`` set, the folder classes it names are decided by how full the drive is instead (OMN-28167):

* ``owner_ended``: a folder whose job name or run id the reading reports ended, at any fill.
* ``drive_over_fill``: while the volume is over the start mark, the oldest other folders until it is not.

A folder a process holds, one with own work or not checked for it, one on the keep list and one of a job not reported
ended is never a target.

A work or job folder (``worktrees``, ``lab_run``) that no job name or run id owns is never a target, whatever its size;
one of the policy's ``large_folder_bytes`` or more also alarms and fails the pass (OMN-28937).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import NamedTuple

from omnimarket.models.model_host_disk_decision import (
    REASON_PRIORITY,
    SECONDS_PER_DAY,
    EnumHostDiskAlarmKind,
    EnumHostDiskReason,
    ModelHostDiskAlarm,
    ModelHostDiskClassPolicy,
    ModelHostDiskCommand,
    ModelHostDiskDecision,
    ModelHostDiskDecisionRequest,
    ModelHostDiskEvictTarget,
    ModelHostDiskFillFolder,
    ModelHostDiskFillPolicy,
    ModelHostDiskHostFill,
    ModelHostDiskHostReading,
    ModelHostDiskPolicy,
)
from omnimarket.models.model_host_disk_orchestrator import (
    EnumHostDiskFailureReason,
    EnumHostDiskRunOutcome,
    ModelHostDiskCommandOutcome,
    ModelHostDiskEvictRequested,
    ModelHostDiskPassOutcome,
    ModelHostDiskRunCompleted,
    run_outcome,
)
from omnimarket.models.model_host_disk_reading import (
    ALL_CLASSES,
    DiskClassName,
    ModelDiskClassReading,
    ModelDiskGroup,
)

#: Never commanded (OMN-28934). A reading holds one total for each: it names no container's restart policy and no
#: volume's name, so a prune could take a stopped container set to restart, or an unnamed volume.
_NEVER_COMMANDED: frozenset[str] = frozenset(
    {"docker_exited_containers", "docker_volumes"}
)


def decide_host_disk(request: ModelHostDiskDecisionRequest) -> ModelHostDiskDecision:
    """Decide, per host, the eviction commands and the alarms."""
    policy = request.policy
    readings = {r.host_name: r for r in request.readings}
    commands: list[ModelHostDiskCommand] = []
    alarms: list[ModelHostDiskAlarm] = []
    fills: list[ModelHostDiskHostFill] = []
    for host in sorted(set(readings) | set(policy.hosts)):
        reading = readings.get(host)
        if reading is None:
            alarms.append(
                ModelHostDiskAlarm(
                    host_name=host,
                    kind=EnumHostDiskAlarmKind.MISSING_READING,
                    detail=f"no disk reading for host {host}",
                    floor_free_bytes=policy.floor_for(host),
                    idempotency_key=f"{host}|{EnumHostDiskAlarmKind.MISSING_READING}|none",
                )
            )
            continue
        age = int((request.now - reading.read_at).total_seconds())
        if age < 0 or age > policy.max_reading_age_seconds:
            alarms.append(
                ModelHostDiskAlarm(
                    host_name=host,
                    kind=EnumHostDiskAlarmKind.STALE_READING,
                    detail=(
                        f"reading of host {host} is {age}s old; "
                        f"the policy allows {policy.max_reading_age_seconds}s"
                    ),
                    floor_free_bytes=policy.floor_for(host),
                    reading_age_seconds=age,
                    reading_read_at=reading.read_at,
                    idempotency_key=(
                        f"{host}|{EnumHostDiskAlarmKind.STALE_READING}|{reading.read_at.isoformat()}"
                    ),
                )
            )
            continue
        if reading.jobs_unread:
            alarms.append(
                ModelHostDiskAlarm(
                    host_name=host,
                    kind=EnumHostDiskAlarmKind.JOBS_UNREAD,
                    detail=(
                        f"the work record of host {host} could not be read; "
                        "no folder is judged by its job"
                    ),
                    floor_free_bytes=policy.floor_for(host),
                    reading_age_seconds=age,
                    reading_read_at=reading.read_at,
                    idempotency_key=(
                        f"{host}|{EnumHostDiskAlarmKind.JOBS_UNREAD}|{reading.read_at.isoformat()}"
                    ),
                )
            )
        floor = policy.floor_for(host)
        volume_path = policy.volume_for(host)
        volume = next((v for v in reading.volumes if v.path == volume_path), None)
        under_floor = False
        if volume is None:
            alarms.append(
                ModelHostDiskAlarm(
                    host_name=host,
                    kind=EnumHostDiskAlarmKind.MISSING_READING,
                    detail=f"volume {volume_path} of host {host} is not in its reading",
                    floor_free_bytes=floor,
                    reading_age_seconds=age,
                    reading_read_at=reading.read_at,
                    idempotency_key=(
                        f"{host}|{EnumHostDiskAlarmKind.MISSING_READING}|{reading.read_at.isoformat()}"
                    ),
                )
            )
        elif volume.free_bytes < floor:
            under_floor = True
            alarms.append(
                ModelHostDiskAlarm(
                    host_name=host,
                    kind=EnumHostDiskAlarmKind.UNDER_FLOOR,
                    detail=(
                        f"host {host} has {volume.free_bytes} bytes free on {volume_path}, "
                        f"under its floor of {floor}"
                    ),
                    free_bytes=volume.free_bytes,
                    floor_free_bytes=floor,
                    reading_age_seconds=age,
                    reading_read_at=reading.read_at,
                    idempotency_key=(
                        f"{host}|{EnumHostDiskAlarmKind.UNDER_FLOOR}|{reading.read_at.isoformat()}"
                    ),
                )
            )
        commands.extend(
            _class_commands(policy, reading, under_floor=under_floor),
        )
        if policy.fill is None:
            continue
        alarms.extend(
            _unowned_alarm(host, reading, folder, age, floor)
            for folder in _unowned_folders(policy.fill, reading)
            if folder.bytes >= policy.fill.large_folder_bytes
        )
        for vol in reading.volumes:
            commands.extend(
                _fill_commands(
                    policy.fill, reading, vol.path, vol.used_bytes, vol.total_bytes
                ),
            )
            if vol.total_bytes > 0:
                fills.append(
                    ModelHostDiskHostFill(
                        host_name=host,
                        volume_path=vol.path,
                        class_names=tuple(
                            dict.fromkeys(
                                c.class_name
                                for c in reading.classes
                                if c.volume_path == vol.path
                            )
                        ),
                        used_fraction=vol.used_bytes / vol.total_bytes,
                        fail_used_fraction=policy.fill.fail_used_fraction,
                    )
                )
        commands.extend(_fill_commands(policy.fill, reading, None, 0, 0))
    return ModelHostDiskDecision(
        decided_at=request.now,
        commands=tuple(commands),
        alarms=tuple(alarms),
        fills=tuple(fills),
    )


#: The classes whose entries are work and job folders, which are only ever removed for an owner.
_OWNED_CLASSES: tuple[DiskClassName, ...] = ("lab_run", "worktrees")


class _UnownedFolder(NamedTuple):
    class_name: DiskClassName
    stem: str
    root_path: str
    volume_path: str
    bytes: int
    age_seconds: int | None


def _unowned_folders(
    fill: ModelHostDiskFillPolicy, reading: ModelHostDiskHostReading
) -> list[_UnownedFolder]:
    """The work and job folder units of the fill classes that no job name or run id owns, of any size.

    A run folder and its context folders are one unit. A unit with an owned member, a name on the keep list or one
    under an open claim is not unowned. Held, own-work and unchecked folders are: being kept gives them no owner.
    """
    ended = frozenset(reading.ended_jobs)
    open_jobs = frozenset(reading.open_jobs)
    out: list[_UnownedFolder] = []
    for class_reading in reading.classes:
        if (
            class_reading.class_name not in fill.classes
            or class_reading.class_name not in _OWNED_CLASSES
            or class_reading.status != "read"
        ):
            continue
        units: dict[str, list[ModelDiskGroup]] = {}
        for group in class_reading.groups:
            stem = _unit_stem(group.package, fill.companion_suffixes)
            units.setdefault(stem, []).append(group)
        for stem, members in sorted(units.items()):
            if any(
                folder_owner(m.package, fill.job_name_patterns, ended) is not None
                or m.package in open_jobs
                or any(re.fullmatch(p, m.package) for p in fill.keep_name_patterns)
                for m in members
            ):
                continue
            ages = [
                m.newest_use_age_seconds
                for m in members
                if m.newest_use_age_seconds is not None
            ]
            out.append(
                _UnownedFolder(
                    class_name=class_reading.class_name,
                    stem=stem,
                    root_path=class_reading.root_path,
                    volume_path=class_reading.volume_path,
                    bytes=sum(m.bytes for m in members),
                    age_seconds=min(ages) if len(ages) == len(members) else None,
                )
            )
    return out


def _unowned_alarm(
    host: str,
    reading: ModelHostDiskHostReading,
    folder: _UnownedFolder,
    reading_age: int,
    floor: int,
) -> ModelHostDiskAlarm:
    path = f"{folder.root_path or folder.class_name}/{folder.stem}"
    age = "unknown" if folder.age_seconds is None else f"{folder.age_seconds}s"
    return ModelHostDiskAlarm(
        host_name=host,
        kind=EnumHostDiskAlarmKind.UNOWNED_LARGE_FOLDER,
        detail=(
            f"host {host} keeps {path}, a folder with no owner: "
            f"{folder.bytes} bytes, age {age}"
        ),
        floor_free_bytes=floor,
        reading_age_seconds=reading_age,
        reading_read_at=reading.read_at,
        volume_path=folder.volume_path,
        folder_path=path,
        folder_bytes=folder.bytes,
        folder_age_seconds=folder.age_seconds,
        idempotency_key=f"{host}|{path}|{EnumHostDiskAlarmKind.UNOWNED_LARGE_FOLDER}",
    )


def _unit_stem(name: str, suffixes: tuple[str, ...]) -> str:
    for suffix in suffixes:
        if suffix and name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def _fill_commands(
    fill: ModelHostDiskFillPolicy,
    reading: ModelHostDiskHostReading,
    volume_path: str | None,
    used_bytes: int,
    total_bytes: int,
) -> list[ModelHostDiskCommand]:
    """One command per folder class of the fill rule, targets in the order the rule chose them."""
    ended = frozenset(reading.ended_jobs)
    unowned = {(u.class_name, u.stem) for u in _unowned_folders(fill, reading)}
    volume_paths = {v.path for v in reading.volumes}
    units: dict[tuple[str, str], list[ModelHostDiskFillFolder]] = {}
    kept_units: set[tuple[str, str]] = set()
    for class_reading in reading.classes:
        if (
            class_reading.class_name not in fill.classes
            or class_reading.status != "read"
        ):
            continue
        if volume_path is not None:
            if class_reading.volume_path != volume_path:
                continue
        elif class_reading.volume_path in volume_paths:
            continue
        for group in class_reading.groups:
            owner = folder_owner(group.package, fill.job_name_patterns, ended)
            key = (
                class_reading.class_name,
                _unit_stem(group.package, fill.companion_suffixes),
            )
            if folder_is_kept(
                name=group.package,
                owner=owner,
                held_copies=group.held_copies,
                own_work=group.own_work,
                ended_jobs=ended,
                open_jobs=frozenset(reading.open_jobs),
                keep_patterns=fill.keep_name_patterns,
            ):
                kept_units.add(key)
                continue
            units.setdefault(key, []).append(
                ModelHostDiskFillFolder(
                    class_name=class_reading.class_name,
                    name=group.package,
                    bytes=group.bytes,
                    age_seconds=group.newest_use_age_seconds,
                    owner_ended=owner is not None,
                )
            )
    unit_folders: list[ModelHostDiskFillFolder] = []
    for (_, stem), members in units.items():
        if (members[0].class_name, stem) in kept_units | unowned:
            continue
        ages = [m.age_seconds for m in members if m.age_seconds is not None]
        unit_folders.append(
            ModelHostDiskFillFolder(
                class_name=members[0].class_name,
                name=stem,
                bytes=sum(m.bytes for m in members),
                age_seconds=min(ages) if len(ages) == len(members) else None,
                owner_ended=any(m.owner_ended for m in members),
            )
        )
    chosen = select_by_fill(
        tuple(unit_folders), used_bytes, total_bytes, fill.start_used_fraction
    )
    out: list[ModelHostDiskCommand] = []
    for class_name in fill.classes:
        targets: list[ModelHostDiskEvictTarget] = []
        for unit in chosen:
            if unit.class_name != class_name:
                continue
            members = sorted(units[(class_name, unit.name)], key=lambda m: m.name)
            for member in members:
                targets.append(
                    ModelHostDiskEvictTarget(
                        package=member.name,
                        revision="",
                        bytes=member.bytes,
                        reason=EnumHostDiskReason.OWNER_ENDED
                        if unit.owner_ended
                        else EnumHostDiskReason.DRIVE_OVER_FILL,
                    )
                )
        if not targets:
            continue
        reasons = {t.reason for t in targets}
        out.append(
            ModelHostDiskCommand(
                host_name=reading.host_name,
                class_name=class_name,
                reason=next(r for r in REASON_PRIORITY if r in reasons),
                targets=tuple(targets),
                reading_read_at=reading.read_at,
                idempotency_key=f"{reading.host_name}|{class_name}|{reading.read_at.isoformat()}",
            )
        )
    return out


def _class_commands(
    policy: ModelHostDiskPolicy,
    reading: ModelHostDiskHostReading,
    *,
    under_floor: bool,
) -> list[ModelHostDiskCommand]:
    by_class = {c.class_name: c for c in reading.classes}
    out: list[ModelHostDiskCommand] = []
    for class_name in ALL_CLASSES:
        class_reading = by_class.get(class_name)
        class_policy = policy.class_policy_for(reading.host_name, class_name)
        if (
            class_reading is None
            or class_policy is None
            or class_reading.status != "read"
            or (policy.fill is not None and class_name in policy.fill.classes)
        ):
            continue
        command = _decide_class(
            reading, class_name, class_reading, class_policy, under_floor=under_floor
        )
        if command is not None:
            out.append(command)
    return out


def _decide_class(
    reading: ModelHostDiskHostReading,
    class_name: DiskClassName,
    class_reading: ModelDiskClassReading,
    class_policy: ModelHostDiskClassPolicy,
    *,
    under_floor: bool,
) -> ModelHostDiskCommand | None:
    if class_name in _NEVER_COMMANDED:
        return None
    keep_days = class_policy.keep_days
    if under_floor and class_policy.pressure_keep_days is not None:
        keep_days = class_policy.pressure_keep_days
    keep_reason = (
        EnumHostDiskReason.HOST_UNDER_FLOOR
        if under_floor and class_policy.pressure_keep_days is not None
        else EnumHostDiskReason.AGE_PAST_KEEP_DAYS
    )
    protected = _newest_revision_of_each_package(class_reading.groups)
    # Candidates: aged, unheld, not the newest of their package. Oldest first, ties by name, so order is fixed.
    candidates = sorted(
        (
            g
            for g in class_reading.groups
            if g.newest_use_age_seconds is not None
            and g.held_copies == 0
            and not g.scan_unreached
            and (g.package, g.revision) not in protected
        ),
        key=lambda g: (-(g.newest_use_age_seconds or 0), g.package, g.revision),
    )
    targets: list[ModelHostDiskEvictTarget] = []
    chosen: set[tuple[str, str]] = set()
    if keep_days is not None:
        window = keep_days * SECONDS_PER_DAY
        for g in candidates:
            if (g.newest_use_age_seconds or 0) > window:
                targets.append(_target(g, keep_reason))
                chosen.add((g.package, g.revision))
    prune_to_bytes: int | None = None
    cap = class_policy.cap_bytes
    if cap is not None:
        remaining = class_reading.total_bytes - sum(t.bytes for t in targets)
        if remaining > cap:
            has_ages = any(
                g.newest_use_age_seconds is not None for g in class_reading.groups
            )
            if not has_ages:
                prune_to_bytes = cap
            for g in candidates:
                if remaining <= cap:
                    break
                if (g.package, g.revision) in chosen:
                    continue
                targets.append(_target(g, EnumHostDiskReason.CLASS_OVER_CAP))
                chosen.add((g.package, g.revision))
                remaining -= g.bytes
    if not targets and prune_to_bytes is None:
        return None
    targets.sort(key=lambda t: (t.package, t.revision))
    reasons = {t.reason for t in targets}
    if prune_to_bytes is not None:
        reasons.add(EnumHostDiskReason.CLASS_OVER_CAP)
    top = next(r for r in REASON_PRIORITY if r in reasons)
    return ModelHostDiskCommand(
        host_name=reading.host_name,
        class_name=class_name,
        reason=top,
        targets=tuple(targets),
        prune_to_bytes=prune_to_bytes,
        reading_read_at=reading.read_at,
        idempotency_key=f"{reading.host_name}|{class_name}|{reading.read_at.isoformat()}",
    )


def _newest_revision_of_each_package(
    groups: tuple[ModelDiskGroup, ...],
) -> set[tuple[str, str]]:
    """The (package, revision) of the most recently used group of every package, held or not."""
    newest: dict[str, ModelDiskGroup] = {}
    for g in groups:
        age = g.newest_use_age_seconds
        if age is None:
            continue
        current = newest.get(g.package)
        if current is None or (age, g.revision) < (
            current.newest_use_age_seconds or 0,
            current.revision,
        ):
            newest[g.package] = g
    return {(g.package, g.revision) for g in newest.values()}


def _target(
    group: ModelDiskGroup, reason: EnumHostDiskReason
) -> ModelHostDiskEvictTarget:
    return ModelHostDiskEvictTarget(
        package=group.package,
        revision=group.revision,
        bytes=group.bytes,
        reason=reason,
    )


def folder_owner(
    name: str, job_patterns: tuple[str, ...], ended_jobs: frozenset[str]
) -> str | None:
    """The job name or run id that owns the folder ``name``, or None when nothing names one."""
    if name in ended_jobs:
        return name
    for pattern in job_patterns:
        match = re.fullmatch(pattern, name)
        if match is not None:
            return match.group("job")
    return None


def folder_is_kept(
    *,
    name: str,
    owner: str | None,
    held_copies: int,
    own_work: bool | None,
    ended_jobs: frozenset[str],
    open_jobs: frozenset[str],
    keep_patterns: tuple[str, ...],
) -> bool:
    """True when the cleaner must not touch the folder ``name``."""
    if held_copies > 0:
        return True
    if name in open_jobs or owner in open_jobs:
        return True
    if own_work is not False:
        return True
    if any(re.fullmatch(pattern, name) for pattern in keep_patterns):
        return True
    if owner is not None and owner not in ended_jobs:
        return True
    return False


def select_by_fill(
    folders: tuple[ModelHostDiskFillFolder, ...],
    used_bytes: int,
    total_bytes: int,
    start_used_fraction: float,
) -> tuple[ModelHostDiskFillFolder, ...]:
    """The folders to remove: every ended job's, then the oldest others until the volume is not over the mark."""
    chosen = []
    chosen_bytes = 0
    ended = sorted(
        (folder for folder in folders if folder.owner_ended),
        key=lambda folder: (folder.class_name, folder.name),
    )
    for folder in ended:
        chosen.append(folder)
        chosen_bytes += folder.bytes
    if total_bytes != 0:
        others = []
        for folder in folders:
            if not folder.owner_ended and folder.age_seconds is not None:
                others.append((folder.age_seconds, folder))
        others.sort(key=lambda pair: (-pair[0], pair[1].class_name, pair[1].name))
        for _, folder in others:
            if used_bytes - chosen_bytes > start_used_fraction * total_bytes:
                chosen.append(folder)
                chosen_bytes += folder.bytes
            else:
                break
    return tuple(chosen)


def decide_pass_outcome(
    *,
    host_name: str,
    used_fraction: float,
    fail_used_fraction: float,
    practice_mode: bool,
    commands: tuple[ModelHostDiskEvictRequested, ...],
    outcomes: tuple[ModelHostDiskCommandOutcome, ...],
    volume_path: str = "/",
) -> ModelHostDiskPassOutcome:
    """One host's pass: folders attempted, done and failed, the bytes freed, and whether the pass failed."""
    attempted = sum(len(command.command.targets) for command in commands)
    outcome_by_key = {outcome.idempotency_key: outcome for outcome in outcomes}
    command_keys = {command.idempotency_key for command in commands}
    failed = sum(
        len(command.command.targets)
        for command in commands
        if command.idempotency_key not in outcome_by_key
        or outcome_by_key[command.idempotency_key].status == "failed"
    )
    if practice_mode:
        done = 0
        freed_bytes = 0
    else:
        done = sum(
            outcome.evicted_count
            for outcome in outcomes
            if outcome.idempotency_key in command_keys and outcome.status == "completed"
        )
        freed_bytes = sum(
            outcome.bytes_freed
            for outcome in outcomes
            if outcome.idempotency_key in command_keys and outcome.status == "completed"
        )
    status = (
        "failed" if used_fraction > fail_used_fraction and freed_bytes == 0 else "done"
    )
    return ModelHostDiskPassOutcome(
        host_name=host_name,
        volume_path=volume_path,
        used_fraction=used_fraction,
        attempted=attempted,
        done=done,
        failed=failed,
        freed_bytes=freed_bytes,
        status=status,
    )


def decide_run_passes(
    run: ModelHostDiskRunCompleted,
) -> tuple[ModelHostDiskRunCompleted, tuple[ModelHostDiskAlarm, ...]]:
    """The run record with one pass outcome per filled host, and the alarm of every pass that freed nothing.

    A large folder with no owner fails its volume's pass and the run; its alarm was raised by the decision.
    """
    if run.decision is None:
        return run, ()
    unowned = {
        (a.host_name, a.volume_path)
        for a in run.decision.alarms
        if a.kind is EnumHostDiskAlarmKind.UNOWNED_LARGE_FOLDER
    }
    if not run.decision.fills and not unowned:
        return run, ()
    passes: list[ModelHostDiskPassOutcome] = []
    alarms: list[ModelHostDiskAlarm] = []
    for fill in run.decision.fills:
        outcome = decide_pass_outcome(
            host_name=fill.host_name,
            used_fraction=fill.used_fraction,
            fail_used_fraction=fill.fail_used_fraction,
            practice_mode=run.practice_mode,
            commands=tuple(
                c
                for c in run.commands
                if c.command.host_name == fill.host_name
                and c.command.class_name in fill.class_names
            ),
            outcomes=run.results,
            volume_path=fill.volume_path,
        )
        full = outcome.status == "failed"
        if (fill.host_name, fill.volume_path) in unowned:
            outcome = outcome.model_copy(update={"status": "failed"})
        passes.append(outcome)
        if full:
            alarms.append(
                ModelHostDiskAlarm(
                    host_name=fill.host_name,
                    kind=EnumHostDiskAlarmKind.FULL_AND_NOTHING_FREED,
                    detail=(
                        f"host {fill.host_name} volume {fill.volume_path} is {fill.used_fraction:.0%} full, over its mark of "
                        f"{fill.fail_used_fraction:.0%}, and the pass freed nothing"
                    ),
                    idempotency_key=f"{fill.host_name}|{fill.volume_path}|{EnumHostDiskAlarmKind.FULL_AND_NOTHING_FREED}",
                )
            )
    update: dict[str, object] = {
        "passes": tuple(passes),
        "alarms_sent": (*run.alarms_sent, *alarms),
    }
    if alarms or unowned:
        update["outcome"] = EnumHostDiskRunOutcome.FAILED
    return run.model_copy(update=update), tuple(alarms)


def decide_closed_run(
    run: ModelHostDiskRunCompleted,
    outcomes: Mapping[str, ModelHostDiskCommandOutcome],
    *,
    deadline_at: datetime,
    finished_at: datetime,
) -> tuple[ModelHostDiskRunCompleted, tuple[ModelHostDiskAlarm, ...]]:
    """The record of a closed run and the alarms of its failed passes.

    A command without an outcome fails as ``no_result_by_deadline``.
    """
    unanswered = {
        c.idempotency_key: ModelHostDiskCommandOutcome(
            idempotency_key=c.idempotency_key,
            host_name=c.command.host_name,
            class_name=c.command.class_name,
            status="failed",
            failure_reason=EnumHostDiskFailureReason.NO_RESULT_BY_DEADLINE,
            detail=f"no result by {deadline_at.isoformat()}",
        )
        for c in run.commands
        if c.idempotency_key not in outcomes
    }
    merged = {**unanswered, **outcomes}
    ordered = tuple(merged[c.idempotency_key] for c in run.commands)
    closed = run.model_copy(
        update={
            "finished_at": finished_at,
            "results": ordered,
            "outcome": run_outcome(ordered),
        }
    )
    return decide_run_passes(closed)


class HandlerHostDiskDecision:
    """ONEX handler for the host disk decision compute."""

    def handle(self, request: ModelHostDiskDecisionRequest) -> ModelHostDiskDecision:
        return decide_host_disk(request)
