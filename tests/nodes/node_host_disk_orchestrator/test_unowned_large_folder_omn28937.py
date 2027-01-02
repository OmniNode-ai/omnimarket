# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A work or job folder with no owner is kept; a large one fails the pass and alarms (OMN-28937)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.model_host_disk_decision import (
    EnumHostDiskAlarmKind,
    ModelHostDiskPolicy,
)
from omnimarket.models.model_host_disk_orchestrator import (
    EnumHostDiskRunOutcome,
    ModelHostDiskEvictRequested,
    ModelHostDiskRunCompleted,
)
from omnimarket.models.model_host_disk_reading import (
    DiskClassName,
    ModelDiskClassReading,
    ModelDiskGroup,
    ModelHostDiskRead,
    ModelHostDiskVolume,
)
from omnimarket.nodes.node_host_disk_orchestrator.handlers.model_slack_command import (
    ModelHostDiskSlackCommand,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskReadingSettings,
    ModelWatermarkHost,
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
    overlay,
    payloads,
    tick,
)

pytestmark = pytest.mark.unit

HOST = "example-host-a"
TOTAL = 100 * GIB
ENDED = "example-ended-job"
MARK = 20 * GIB
ROOT = "/example/runs"
FILL: dict[str, Any] = {
    "classes": ["lab_run"],
    "start_used_fraction": 0.70,
    "fail_used_fraction": 0.75,
    "large_folder_bytes": MARK,
    "job_name_patterns": [r"rlane-(?P<job>.+)-[0-9a-f]{6}(?:\.ctx)?"],
    "keep_name_patterns": [r"claude-[0-9]+"],
}


def _policy(fill: dict[str, Any] | None = None) -> ModelHostDiskPolicy:
    document = example_policy_document()
    document["hosts"] = {HOST: {}}
    document["defaults"]["floor_free_bytes"] = GIB
    document["fill"] = FILL if fill is None else fill
    return ModelHostDiskPolicy.model_validate(document)


def _folder(
    name: str, *, size: int = MARK, age_days: int = 10, own_work: bool | None = False
) -> ModelDiskGroup:
    return ModelDiskGroup(
        package=name,
        revision="",
        copies=1,
        bytes=size,
        newest_use_age_seconds=age_days * DAY,
        oldest_use_age_seconds=age_days * DAY,
        held_copies=0,
        own_work=own_work,
    )


def _read(
    *folders: ModelDiskGroup,
    used_gib: int = 50,
    volume_path: str = "/",
    open_jobs: tuple[str, ...] = (),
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
                class_name="lab_run",
                status="read",
                volume_path=volume_path,
                root_path=ROOT,
                total_bytes=sum(f.bytes for f in folders),
                entry_count=len(folders),
                revision_count=len(folders),
                groups=folders,
            ),
        ),
        ended_jobs=(ENDED,),
        open_jobs=open_jobs,
    )


def _run(
    read: ModelHostDiskRead, *, practice: bool = True
) -> tuple[Orchestrator, list[Any]]:
    orchestrator = Orchestrator(
        pol=_policy(), ovl=overlay().model_copy(update={"practice_mode": practice})
    )
    orchestrator.read(read)
    return orchestrator, payloads(orchestrator.scheduled.handle(tick(T0)))


def _targets(sent: list[Any]) -> list[str]:
    return sorted(
        t.package
        for p in sent
        if isinstance(p, ModelHostDiskEvictRequested)
        for t in p.command.targets
    )


def _record(sent: list[Any]) -> ModelHostDiskRunCompleted:
    [record] = [p for p in sent if isinstance(p, ModelHostDiskRunCompleted)]
    return record


def _unowned_alarms(sent: list[Any]) -> list[str]:
    kind = EnumHostDiskAlarmKind.UNOWNED_LARGE_FOLDER.value
    return [
        p.text
        for p in sent
        if isinstance(p, ModelHostDiskSlackCommand) and kind in p.text
    ]


def test_unowned_large_folder_fails_the_pass_and_alarms() -> None:
    _, sent = _run(_read(_folder("stray-work", age_days=12)))

    record = _record(sent)
    assert record.outcome is EnumHostDiskRunOutcome.FAILED
    [done] = record.passes
    assert done.status == "failed"
    [text] = _unowned_alarms(sent)
    for part in (HOST, f"{ROOT}/stray-work", str(MARK), str(12 * DAY)):
        assert part in text
    [alarm] = record.alarms_sent
    assert alarm.kind is EnumHostDiskAlarmKind.UNOWNED_LARGE_FOLDER
    assert (alarm.folder_path, alarm.folder_bytes, alarm.folder_age_seconds) == (
        f"{ROOT}/stray-work",
        MARK,
        12 * DAY,
    )


def test_unowned_large_folder_is_never_a_target_over_the_start_mark() -> None:
    _, sent = _run(
        _read(
            _folder("stray-work"),
            _folder("stray-small", size=GIB),
            used_gib=90,
        )
    )

    assert _targets(sent) == []
    assert len(_unowned_alarms(sent)) == 1


@pytest.mark.parametrize("class_name", ["temp", "user_cache"])
def test_unowned_large_folder_rule_leaves_the_other_classes(
    class_name: DiskClassName,
) -> None:
    read = _read(_folder("stray-entry"), used_gib=90)
    [entries] = read.classes
    orchestrator = Orchestrator(
        pol=_policy({**FILL, "classes": [class_name]}), ovl=overlay()
    )
    orchestrator.read(
        read.model_copy(
            update={"classes": (entries.model_copy(update={"class_name": class_name}),)}
        )
    )

    sent = payloads(orchestrator.scheduled.handle(tick(T0)))

    assert _targets(sent) == ["stray-entry"]
    assert _unowned_alarms(sent) == []


def test_unowned_large_folder_fails_a_pass_that_freed_bytes() -> None:
    orchestrator, sent = _run(
        _read(_folder("stray-work"), _folder(f"rlane-{ENDED}-0a1b2c", size=5 * GIB)),
        practice=False,
    )
    [request] = [p for p in sent if isinstance(p, ModelHostDiskEvictRequested)]
    record = _record(payloads(orchestrator.completed.handle(completed_for(request))))

    [done] = record.passes
    assert done.freed_bytes == 5 * GIB
    assert done.status == "failed"
    assert record.outcome is EnumHostDiskRunOutcome.FAILED


def test_unowned_large_folder_with_own_work_still_alarms() -> None:
    _, sent = _run(_read(_folder("stray-work", own_work=True)))

    assert len(_unowned_alarms(sent)) == 1


def test_unowned_large_folder_on_a_volume_not_in_the_reading_fails_the_run() -> None:
    _, sent = _run(_read(_folder("stray-work"), volume_path="/elsewhere"))

    assert len(_unowned_alarms(sent)) == 1
    assert _record(sent).outcome is EnumHostDiskRunOutcome.FAILED


def test_unowned_large_folder_and_its_context_folder_are_sized_as_one() -> None:
    _, sent = _run(
        _read(
            _folder("stray-work", size=MARK // 2),
            _folder("stray-work.ctx", size=MARK // 2, age_days=3),
        )
    )

    [alarm] = _record(sent).alarms_sent
    assert (alarm.folder_path, alarm.folder_bytes, alarm.folder_age_seconds) == (
        f"{ROOT}/stray-work",
        MARK,
        3 * DAY,
    )


@pytest.mark.parametrize(
    ("folder", "open_jobs"),
    [
        (_folder("stray-small", size=MARK - 1), ()),
        (_folder(f"rlane-{ENDED}-0a1b2c"), ()),
        (_folder("rlane-example-live-job-0a1b2c"), ()),
        (_folder("claude-1000"), ()),
        (_folder("claimed-folder"), ("claimed-folder",)),
    ],
    ids=["under-the-mark", "ended-job", "job-not-ended", "kept-name", "open-claim"],
)
def test_unowned_large_folder_control_raises_no_alarm(
    folder: ModelDiskGroup, open_jobs: tuple[str, ...]
) -> None:
    _, sent = _run(_read(folder, open_jobs=open_jobs))

    assert _unowned_alarms(sent) == []
    # A run with a command out has no record yet.
    assert all(
        p.outcome is not EnumHostDiskRunOutcome.FAILED
        for p in sent
        if isinstance(p, ModelHostDiskRunCompleted)
    )


def test_unowned_large_folder_planted_on_disk_is_named_by_its_path(
    tmp_path: Path,
) -> None:
    planted = tmp_path / "stray-work"
    planted.mkdir()
    (planted / "blob").write_bytes(b"x" * 65536)
    host = ModelWatermarkHost.model_validate(
        {
            "name": HOST,
            "scheduler": "systemd-user",
            "reading_file": str(tmp_path / "reading.json"),
            "admission_floor_gb": 1,
            "volumes": [{"path": "/", "warn_percent": 80, "page_percent": 90}],
            "class_roots": [{"name": "lab_run", "path": str(tmp_path)}],
        }
    )
    readings = HostDiskClassReader(process_references=lambda: None).read_classes(
        host,
        ModelHostDiskReadingSettings(
            tolerance_percent=1,
            bus_lane="dev",
            read_topic="example.read",
            failed_topic="example.failed",
            max_groups_per_class=10,
            interval_seconds=60,
        ),
    )
    [lab_run] = [r for r in readings if r.class_name == "lab_run"]
    read = _read().model_copy(update={"classes": (lab_run,)})
    orchestrator = Orchestrator(
        pol=_policy({**FILL, "large_folder_bytes": 4096}), ovl=overlay()
    )
    orchestrator.read(read)

    sent = payloads(orchestrator.scheduled.handle(tick(T0)))

    [text] = _unowned_alarms(sent)
    assert str(planted) in text
    assert _record(sent).outcome is EnumHostDiskRunOutcome.FAILED


def test_unowned_large_folder_mark_is_a_required_setting() -> None:
    fill = {k: v for k, v in FILL.items() if k != "large_folder_bytes"}

    with pytest.raises(ValidationError, match="large_folder_bytes"):
        _policy(fill)
