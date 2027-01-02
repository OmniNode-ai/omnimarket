# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC172 (OMN-28167): the disk cleaner acts by how full the drive is. Synthetic hosts, names and values only."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.model_host_disk_decision import (
    EnumHostDiskAlarmKind,
    EnumHostDiskReason,
    ModelHostDiskPolicy,
)
from omnimarket.models.model_host_disk_orchestrator import (
    EnumHostDiskFailureReason,
    EnumHostDiskRunOutcome,
    ModelHostDiskEvictCompleted,
    ModelHostDiskEvictRequested,
    ModelHostDiskLowReported,
    ModelHostDiskRunCompleted,
)
from omnimarket.models.model_host_disk_reading import (
    DiskClassName,
    ModelDiskClassReading,
    ModelDiskGroup,
    ModelHostDiskRead,
    ModelHostDiskVolume,
)
from omnimarket.nodes.node_host_disk_decision_compute.handlers.handler_host_disk_decision import (
    decide_pass_outcome,
)
from omnimarket.nodes.node_host_disk_orchestrator.handlers.model_slack_command import (
    ModelHostDiskSlackCommand,
)
from tests.nodes.node_host_disk_decision_compute.decision_inputs import (
    DAY,
    GIB,
    example_policy_document,
)

from .orchestrator_inputs import (
    T0,
    Orchestrator,
    completed_for,
    failed_for,
    overlay,
    payloads,
    tick,
)

pytestmark = pytest.mark.unit

HOST = "example-host-a"
TOTAL = 100 * GIB
ENDED = "example-ended-job"
LIVE = "example-live-job"
RUN_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
FILL = {
    "classes": ["temp", "lab_run"],
    "start_used_fraction": 0.70,
    "fail_used_fraction": 0.75,
    "large_folder_bytes": 50 * GIB,
    "job_name_patterns": [
        r"rlane-(?P<job>.+)-[0-9a-f]{6}(?:\.ctx)?",
        r"(?P<job>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    ],
    "keep_name_patterns": [r"claude-[0-9]+"],
}


def _policy(**changes: Any) -> ModelHostDiskPolicy:
    document = example_policy_document()
    document["hosts"] = {HOST: {}}
    document["defaults"]["floor_free_bytes"] = GIB
    document["fill"] = {**FILL, **changes}
    return ModelHostDiskPolicy.model_validate(document)


def _folder(
    name: str,
    *,
    age_days: int | None = 10,
    gib: int = 5,
    held: int = 0,
    own_work: bool | None = False,
) -> ModelDiskGroup:
    age = None if age_days is None else age_days * DAY
    return ModelDiskGroup(
        package=name,
        revision="",
        copies=1,
        bytes=gib * GIB,
        newest_use_age_seconds=age,
        oldest_use_age_seconds=age,
        held_copies=held,
        own_work=own_work,
    )


def _read(
    *folders: ModelDiskGroup,
    used_gib: int,
    ended: tuple[str, ...] = (ENDED, RUN_ID),
    class_name: DiskClassName = "temp",
    volume_path: str = "/",
) -> ModelHostDiskRead:
    return ModelHostDiskRead(
        correlation_id="read-1",
        host_name=HOST,
        read_at=T0,
        volumes=(
            ModelHostDiskVolume(
                path="/",
                total_bytes=TOTAL,
                free_bytes=TOTAL - used_gib * GIB,
                used_bytes=used_gib * GIB,
            ),
        ),
        classes=(
            ModelDiskClassReading(
                class_name=class_name,
                status="read",
                volume_path=volume_path,
                total_bytes=sum(f.bytes for f in folders),
                entry_count=len(folders),
                revision_count=len(folders),
                groups=folders,
            ),
        ),
        ended_jobs=ended,
    )


def _run(
    read: ModelHostDiskRead,
    *,
    policy: ModelHostDiskPolicy | None = None,
    practice: bool = True,
) -> tuple[Orchestrator, list[Any]]:
    orchestrator = Orchestrator(
        pol=policy or _policy(),
        ovl=overlay().model_copy(update={"practice_mode": practice}),
    )
    orchestrator.read(read)
    return orchestrator, payloads(orchestrator.scheduled.handle(tick(T0)))


def _requests(sent: list[Any]) -> list[ModelHostDiskEvictRequested]:
    return [p for p in sent if isinstance(p, ModelHostDiskEvictRequested)]


def _targets(sent: list[Any]) -> list[str]:
    return sorted(t.package for r in _requests(sent) for t in r.command.targets)


def _record(sent: list[Any]) -> ModelHostDiskRunCompleted:
    [record] = [p for p in sent if isinstance(p, ModelHostDiskRunCompleted)]
    return record


def _full_alarms(sent: list[Any]) -> list[str]:
    kind = EnumHostDiskAlarmKind.FULL_AND_NOTHING_FREED.value
    return [
        p.text
        for p in sent
        if isinstance(p, ModelHostDiskSlackCommand) and kind in p.text
    ]


def _completed(
    orchestrator: Orchestrator, requests: list[ModelHostDiskEvictRequested]
) -> list[Any]:
    out: list[Any] = []
    for request in requests:
        out.extend(payloads(orchestrator.completed.handle(completed_for(request))))
    return out


def test_temp_retention_by_fill_full_drive_that_frees_nothing_is_a_failed_pass() -> (
    None
):
    _, sent = _run(_read(_folder("unknown-work", own_work=None), used_gib=80))
    record = _record(sent)
    assert record.outcome is EnumHostDiskRunOutcome.FAILED
    assert len(_full_alarms(sent)) == 1
    [done] = record.passes
    assert (done.status, done.attempted, done.done, done.failed) == ("failed", 0, 0, 0)
    assert done.freed_bytes == 0
    assert [a.kind for a in record.alarms_sent] == [
        EnumHostDiskAlarmKind.FULL_AND_NOTHING_FREED
    ]


def test_temp_retention_by_fill_between_the_marks_frees_nothing_and_does_not_fail() -> (
    None
):
    _, sent = _run(_read(_folder("unknown-work", own_work=None), used_gib=72))
    record = _record(sent)
    assert record.outcome is EnumHostDiskRunOutcome.NOTHING_DUE
    assert _full_alarms(sent) == []
    assert record.passes[0].status == "done"


def test_temp_retention_by_fill_dry_run_results_on_a_full_drive_free_nothing() -> None:
    orchestrator, sent = _run(_read(_folder("old-stray"), used_gib=80))
    requests = _requests(sent)
    assert requests
    assert all(r.practice_mode for r in requests)
    closed = _completed(orchestrator, requests)
    record = _record(closed)
    assert record.outcome is EnumHostDiskRunOutcome.FAILED
    assert len(_full_alarms(closed)) == 1
    assert (record.passes[0].attempted, record.passes[0].freed_bytes) == (1, 0)


def test_temp_retention_by_fill_bytes_freed_on_a_full_drive_is_a_done_pass() -> None:
    orchestrator, sent = _run(_read(_folder("old-stray"), used_gib=80), practice=False)
    closed = _completed(orchestrator, _requests(sent))
    record = _record(closed)
    assert record.outcome is EnumHostDiskRunOutcome.COMPLETED
    assert _full_alarms(closed) == []
    [done] = record.passes
    assert (done.status, done.attempted, done.done, done.failed) == ("done", 1, 1, 0)
    assert done.freed_bytes == 5 * GIB


def test_temp_retention_by_fill_a_result_that_freed_nothing_fails_the_pass() -> None:
    orchestrator, sent = _run(_read(_folder("old-stray"), used_gib=80), practice=False)
    [request] = _requests(sent)
    closed = payloads(
        orchestrator.completed.handle(
            ModelHostDiskEvictCompleted(
                idempotency_key=request.idempotency_key,
                host_name=HOST,
                class_name="temp",
                practice_mode=False,
                evicted_count=0,
                bytes_freed=0,
            )
        )
    )
    assert _record(closed).outcome is EnumHostDiskRunOutcome.FAILED
    assert len(_full_alarms(closed)) == 1


def test_temp_retention_by_fill_an_effect_error_fails_the_pass() -> None:
    orchestrator, sent = _run(_read(_folder("old-stray"), used_gib=80), practice=False)
    [request] = _requests(sent)
    closed = payloads(
        orchestrator.failed.handle(
            failed_for(request, EnumHostDiskFailureReason.EFFECT_ERROR)
        )
    )
    record = _record(closed)
    assert record.outcome is EnumHostDiskRunOutcome.FAILED
    assert record.passes[0].failed == 1
    assert len(_full_alarms(closed)) == 1


def test_temp_retention_by_fill_no_result_by_the_deadline_fails_the_pass() -> None:
    orchestrator, sent = _run(_read(_folder("old-stray"), used_gib=80), practice=False)
    assert _requests(sent)
    late = T0 + dt.timedelta(seconds=orchestrator.overlay.result_deadline_seconds + 1)
    closed = payloads(orchestrator.scheduled.handle(tick(late)))
    [record] = [
        p for p in closed if isinstance(p, ModelHostDiskRunCompleted) and p.commands
    ]
    assert record.outcome is EnumHostDiskRunOutcome.FAILED
    assert len(_full_alarms(closed)) == 1


def test_temp_retention_by_fill_an_ended_job_loses_its_folders_below_the_mark() -> None:
    _, sent = _run(
        _read(
            _folder(f"rlane-{ENDED}-0a1b2c"),
            _folder(RUN_ID),
            _folder(f"rlane-{LIVE}-0a1b2c"),
            _folder("old-stray"),
            used_gib=50,
        )
    )
    assert _targets(sent) == sorted([f"rlane-{ENDED}-0a1b2c", RUN_ID])
    [request] = _requests(sent)
    assert request.command.reason is EnumHostDiskReason.OWNER_ENDED


def test_temp_retention_by_fill_a_folder_named_as_an_ended_job_is_that_jobs() -> None:
    _, sent = _run(_read(_folder(ENDED), used_gib=50, class_name="lab_run"))
    assert _targets(sent) == [ENDED]


def test_temp_retention_by_fill_over_the_mark_takes_the_oldest_until_under() -> None:
    _, sent = _run(
        _read(
            _folder("new-stray", age_days=2),
            _folder("oldest-stray", age_days=30),
            _folder("older-stray", age_days=20),
            used_gib=80,
        )
    )
    assert _targets(sent) == ["older-stray", "oldest-stray"]
    [request] = _requests(sent)
    assert request.command.reason is EnumHostDiskReason.DRIVE_OVER_FILL


def test_temp_retention_by_fill_at_the_start_mark_takes_nothing_of_no_job() -> None:
    _, sent = _run(_read(_folder("old-stray"), used_gib=70))
    assert _requests(sent) == []


def test_temp_retention_by_fill_never_touches_use_own_work_or_the_keep_list() -> None:
    ended = f"rlane-{ENDED}"
    _, sent = _run(
        _read(
            _folder(f"{ended}-000001", held=1),
            _folder(f"{ended}-000002", own_work=True),
            _folder(f"{ended}-000003", own_work=None),
            _folder("claude-1000"),
            _folder(f"rlane-{LIVE}-000004"),
            _folder("unknown-age", age_days=None),
            used_gib=90,
        )
    )
    assert _requests(sent) == []
    assert _record(sent).outcome is EnumHostDiskRunOutcome.FAILED


def test_temp_retention_by_fill_a_job_not_reported_ended_keeps_its_folder() -> None:
    _, sent = _run(_read(_folder(f"rlane-{ENDED}-0a1b2c"), used_gib=90, ended=()))
    assert _requests(sent) == []


def test_temp_retention_by_fill_without_the_fill_settings_nothing_changes() -> None:
    document = example_policy_document()
    document["hosts"] = {HOST: {}}
    document["defaults"]["floor_free_bytes"] = GIB
    _, sent = _run(
        _read(_folder(ENDED), used_gib=90),
        policy=ModelHostDiskPolicy.model_validate(document),
    )
    assert _requests(sent) == []
    assert _record(sent).passes == ()


@pytest.mark.parametrize(
    "changes",
    [
        {"job_name_patterns": ["rlane-.+"]},
        {"job_name_patterns": ["("]},
        {"keep_name_patterns": ["("]},
        {"classes": []},
        {"classes": ["uv_cache"]},
        {"classes": ["temp", "temp"]},
        {"start_used_fraction": 0.8, "fail_used_fraction": 0.75},
        {"start_used_fraction": 70},
    ],
)
def test_temp_retention_by_fill_unsafe_settings_are_refused(
    changes: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        _policy(**changes)


def test_temp_retention_by_fill_an_unread_class_on_a_full_drive_fails() -> None:
    read = _read(used_gib=80).model_copy(
        update={
            "classes": (
                ModelDiskClassReading(
                    class_name="temp", status="unread", unread_reason="unreadable"
                ),
            )
        }
    )
    _, sent = _run(read)
    assert _record(sent).outcome is EnumHostDiskRunOutcome.FAILED


def test_temp_retention_by_fill_an_empty_volume_size_gives_no_pass_outcome() -> None:
    read = _read(_folder("old-stray"), used_gib=0).model_copy(
        update={
            "volumes": (
                ModelHostDiskVolume(
                    path="/", total_bytes=0, free_bytes=0, used_bytes=0
                ),
            )
        }
    )
    _, sent = _run(read)
    assert _record(sent).passes == ()


def test_temp_retention_by_fill_the_reading_without_facts_keeps_its_wire_shape() -> (
    None
):
    read = _read(_folder("x", own_work=None), used_gib=1, ended=())
    wire = read.model_dump(mode="json")
    assert "ended_jobs" not in wire
    assert "own_work" not in wire["classes"][0]["groups"][0]


def test_temp_retention_by_fill_at_the_fail_mark_is_not_a_failed_pass() -> None:
    _, sent = _run(_read(_folder("unknown-work", own_work=None), used_gib=75))
    record = _record(sent)
    assert record.outcome is EnumHostDiskRunOutcome.NOTHING_DUE
    assert _full_alarms(sent) == []


def test_temp_retention_by_fill_a_partial_name_match_names_no_job_and_no_keep() -> None:
    _, sent = _run(
        _read(
            _folder(f"notes-{RUN_ID}-kept", age_days=1),
            _folder("claude-1000-notes", age_days=30),
            used_gib=72,
        )
    )
    assert _targets(sent) == ["claude-1000-notes"]
    [request] = _requests(sent)
    assert request.command.reason is EnumHostDiskReason.DRIVE_OVER_FILL


def test_temp_retention_by_fill_a_fill_class_takes_no_cap_prune() -> None:
    document = example_policy_document()
    document["hosts"] = {HOST: {}}
    document["defaults"]["floor_free_bytes"] = GIB
    document["defaults"]["classes"]["lab_run"] = {"cap_bytes": GIB}
    document["fill"] = FILL
    _, sent = _run(
        _read(
            _folder("no-age", age_days=None, own_work=True),
            used_gib=50,
            class_name="lab_run",
        ),
        policy=ModelHostDiskPolicy.model_validate(document),
    )
    assert _requests(sent) == []


def test_temp_retention_by_fill_a_class_the_rule_does_not_name_is_left() -> None:
    _, sent = _run(
        _read(_folder(ENDED), used_gib=90, class_name="user_cache"),
    )
    assert _requests(sent) == []


def test_temp_retention_by_fill_a_result_delivered_twice_is_counted_once() -> None:
    document = example_policy_document()
    document["hosts"] = {HOST: {}, "example-host-b": {}}
    document["defaults"]["floor_free_bytes"] = GIB
    document["fill"] = FILL
    orchestrator = Orchestrator(
        pol=ModelHostDiskPolicy.model_validate(document),
        ovl=overlay().model_copy(update={"practice_mode": False}),
    )
    first = _read(_folder("old-stray"), used_gib=80)
    orchestrator.read(first)
    orchestrator.read(first.model_copy(update={"host_name": "example-host-b"}))
    requests = _requests(payloads(orchestrator.scheduled.handle(tick(T0))))
    assert len(requests) == 2
    first_only = _completed(orchestrator, [requests[0], requests[0]])
    assert first_only == []
    record = _record(_completed(orchestrator, [requests[1]]))
    assert record.outcome is EnumHostDiskRunOutcome.COMPLETED
    assert [(p.host_name, p.done, p.freed_bytes) for p in record.passes] == [
        ("example-host-a", 1, 5 * GIB),
        ("example-host-b", 1, 5 * GIB),
    ]


def test_temp_retention_by_fill_a_result_after_the_deadline_changes_nothing() -> None:
    orchestrator, sent = _run(_read(_folder("old-stray"), used_gib=80), practice=False)
    [request] = _requests(sent)
    late = T0 + dt.timedelta(seconds=orchestrator.overlay.result_deadline_seconds + 1)
    orchestrator.scheduled.handle(tick(late))
    after_close = _completed(orchestrator, [request])
    assert after_close == []


def test_temp_retention_by_fill_a_stale_reading_selects_nothing() -> None:
    read = _read(_folder(ENDED), used_gib=90).model_copy(
        update={"read_at": T0 - dt.timedelta(days=2)}
    )
    _, sent = _run(read)
    assert _requests(sent) == []
    assert _record(sent).passes == ()


def test_temp_retention_by_fill_a_reading_without_the_volume_ends_jobs_only() -> None:
    read = _read(_folder(ENDED), _folder("old-stray"), used_gib=90).model_copy(
        update={
            "volumes": (
                ModelHostDiskVolume(
                    path="/elsewhere", total_bytes=1, free_bytes=1, used_bytes=0
                ),
            )
        }
    )
    _, sent = _run(read)
    assert _targets(sent) == [ENDED]


def test_temp_retention_by_fill_the_low_disk_event_applies_the_same_rule() -> None:
    orchestrator = Orchestrator(pol=_policy())
    orchestrator.read(_read(_folder("x", own_work=None), used_gib=90))
    sent = payloads(
        orchestrator.low.handle(
            ModelHostDiskLowReported(host_name=HOST, reported_at=T0)
        )
    )
    assert _record(sent).outcome is EnumHostDiskRunOutcome.FAILED
    assert len(_full_alarms(sent)) == 1


def test_temp_retention_by_fill_an_unnamed_class_counts_for_nothing_freed() -> None:
    named = _read(_folder("young-stray", age_days=2), used_gib=72)
    other = _read(
        _folder("older-elsewhere", age_days=40),
        used_gib=72,
        class_name="user_cache",
    )
    _, sent = _run(
        named.model_copy(update={"classes": (*named.classes, *other.classes)})
    )
    assert _targets(sent) == ["young-stray"]


def test_temp_retention_by_fill_counts_folders_not_commands() -> None:
    orchestrator, sent = _run(
        _read(
            _folder("oldest-stray", age_days=30),
            _folder("older-stray", age_days=20),
            used_gib=80,
        ),
        practice=False,
    )
    record = _record(_completed(orchestrator, _requests(sent)))
    assert (record.passes[0].attempted, record.passes[0].done) == (2, 2)


def _volume(path: str, used_gib: int) -> ModelHostDiskVolume:
    return ModelHostDiskVolume(
        path=path,
        total_bytes=TOTAL,
        free_bytes=TOTAL - used_gib * GIB,
        used_bytes=used_gib * GIB,
    )


def _two_volumes(
    root_gib: int, data_gib: int, *folders: ModelDiskGroup
) -> ModelHostDiskRead:
    """The folders lie on /data; the system volume holds none of the fill classes."""
    read = _read(*folders, used_gib=0, class_name="temp", volume_path="/data")
    return read.model_copy(
        update={"volumes": (_volume("/", root_gib), _volume("/data", data_gib))}
    )


def test_temp_retention_by_fill_a_full_second_volume_is_judged() -> None:
    _, sent = _run(_two_volumes(30, 95, _folder("old-stray", gib=30)))
    assert _targets(sent) == ["old-stray"]


def test_temp_retention_by_fill_a_full_second_volume_that_frees_nothing_alarms() -> (
    None
):
    _, sent = _run(_two_volumes(30, 95, _folder("unknown-work", own_work=None)))
    record = _record(sent)
    assert record.outcome is EnumHostDiskRunOutcome.FAILED
    [alarm] = _full_alarms(sent)
    assert "/data" in alarm
    assert [(p.volume_path, p.status) for p in record.passes] == [
        ("/", "done"),
        ("/data", "failed"),
    ]


def test_temp_retention_by_fill_two_full_volumes_alarm_under_their_own_keys() -> None:
    _, sent = _run(_two_volumes(80, 90, _folder("unknown-work", own_work=None)))
    published = [
        p.idempotency_key for p in sent if isinstance(p, ModelHostDiskSlackCommand)
    ]
    assert len(published) == 2
    assert len(set(published)) == 2


def test_temp_retention_by_fill_a_folder_is_judged_by_its_own_volume() -> None:
    _, sent = _run(_two_volumes(80, 20, _folder("old-stray")))
    assert _requests(sent) == []
    [alarm] = _full_alarms(sent)
    assert "volume / " in alarm


def test_temp_retention_by_fill_bytes_freed_on_one_volume_do_not_clear_another() -> (
    None
):
    orchestrator, sent = _run(
        _two_volumes(80, 90, _folder("old-stray", gib=30)), practice=False
    )
    closed = _completed(orchestrator, _requests(sent))
    record = _record(closed)
    assert [(p.volume_path, p.status, p.freed_bytes) for p in record.passes] == [
        ("/", "failed", 0),
        ("/data", "done", 30 * GIB),
    ]
    assert len(_full_alarms(closed)) == 1


def test_temp_retention_by_fill_a_class_on_no_volume_ends_jobs_only() -> None:
    _, sent = _run(
        _read(_folder(ENDED), _folder("old-stray"), used_gib=90, volume_path="")
    )
    assert _targets(sent) == [ENDED]


PAIR = f"rlane-{ENDED}-0a1b2c"


@pytest.mark.parametrize(
    "kept",
    [{"own_work": True}, {"own_work": None}, {"held": 1}],
)
@pytest.mark.parametrize("member", [PAIR, f"{PAIR}.ctx"])
def test_temp_retention_by_fill_a_run_and_its_context_folder_are_kept_together(
    member: str, kept: dict[str, Any]
) -> None:
    folders = [
        _folder(name, **(kept if name == member else {}))
        for name in (PAIR, f"{PAIR}.ctx")
    ]
    _, sent = _run(_read(*folders, used_gib=90, class_name="lab_run"))
    assert _requests(sent) == []


def test_temp_retention_by_fill_a_kept_name_keeps_its_context_folder() -> None:
    _, sent = _run(
        _read(_folder("claude-1000"), _folder("claude-1000.ctx"), used_gib=90)
    )
    assert _requests(sent) == []


def test_temp_retention_by_fill_an_ended_run_and_its_context_go_together() -> None:
    _, sent = _run(
        _read(_folder(f"{PAIR}.ctx"), _folder(PAIR), used_gib=50, class_name="lab_run")
    )
    assert _targets(sent) == [PAIR, f"{PAIR}.ctx"]


def test_temp_retention_by_fill_a_unit_is_as_new_as_its_newest_folder() -> None:
    _, sent = _run(
        _read(
            _folder("old-pair", age_days=40, gib=6),
            _folder("old-pair.ctx", age_days=1, gib=6),
            _folder("lone-stray", age_days=20, gib=10),
            used_gib=80,
        )
    )
    assert _targets(sent) == ["lone-stray"]


def test_temp_retention_by_fill_a_unit_of_unknown_age_is_not_taken_by_age() -> None:
    _, sent = _run(
        _read(
            _folder("pair", age_days=40),
            _folder("pair.ctx", age_days=None),
            used_gib=90,
        )
    )
    assert _requests(sent) == []


def test_temp_retention_by_fill_ended_folders_are_listed_in_name_order() -> None:
    _, sent = _run(
        _read(
            _folder(f"rlane-{ENDED}-00000c"),
            _folder(f"rlane-{ENDED}-00000a"),
            _folder(f"rlane-{ENDED}-00000b"),
            used_gib=50,
        )
    )
    [request] = _requests(sent)
    assert [t.package for t in request.command.targets] == [
        f"rlane-{ENDED}-00000{x}" for x in "abc"
    ]


def test_temp_retention_by_fill_a_command_with_no_outcome_is_counted_failed() -> None:
    _, sent = _run(_read(_folder("old-stray"), used_gib=80), practice=False)
    requests = tuple(_requests(sent))
    passed = decide_pass_outcome(
        host_name=HOST,
        used_fraction=0.5,
        fail_used_fraction=0.75,
        practice_mode=False,
        commands=requests,
        outcomes=(),
    )
    assert (passed.attempted, passed.failed, passed.done) == (1, 1, 0)
