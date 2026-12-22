# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk drill, the posts people read and the daily verdict (OMN-28174).

The drill runs here with the volume and the unit commands replaced; the reading, the alarm and its state are the real ones. The
units are the ones systemd printed on a pool host on 2026-12-22, where one timer had failed for weeks and nothing said so.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.cleanup_unit_liveness import check_cleanup_units, last_runs
from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import disk_day
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import (
    undeclared_volume_faults,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_drill import (
    UNIT,
    DiskAlarmDrill,
    load_drill,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_disk_day import (
    ModelDiskDay,
    ModelDiskDays,
    ModelDiskDayVerdict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_disk_drill import (
    ModelDiskDrillResult,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelDayVerdictSettings,
    ModelDiskAlarm,
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
    ModelVolumeReading,
    ModelWatermarkHost,
    ModelWatermarkVolume,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 23, 0, 15, tzinfo=UTC)
MOUNTS = (
    "/dev/nvme1n1p2 / ext4 rw 0 0\n/dev/nvme2n1p1 /data ext4 rw 0 0\n/dev/nvme2n1p1 /var/lib/kubelet ext4 rw 0 0\n"
    "/dev/loop3 /snap/core22/3129 squashfs ro 0 0\n/dev/sda2 /boot ext4 rw 0 0\ntmpfs /tmp tmpfs rw 0 0\n"
)


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []
        self.status = "accepted"

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        if self.status == "accepted":
            self.rows.append(rows)
        return ModelAppendOutcome(status=self.status, message=request_id)


class _Channel:
    def __init__(self, delivered: bool = True) -> None:
        self.posts: list[str] = []
        self.delivered = delivered

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        assert category == "host-disk"
        if not self.delivered:
            return ModelAlarmSendReceipt(delivered=False, failure="channel_not_found")
        self.posts.append(text)
        return ModelAlarmSendReceipt(delivered=True, message_ref="1.2")


def _row(**fields: object) -> ModelWatermarkHost:
    return ModelWatermarkHost(
        name="pool-a",
        scheduler="systemd-user",
        reading_file="$HOME/state/pool-a.json",
        admission_floor_gb=10,
        volumes=(ModelWatermarkVolume(path="/", warn_percent=80, page_percent=85),),
        **fields,  # type: ignore[arg-type]
    )


# --------------------------------------------------------------------------- the drill


class _Lab:
    """The host around the drill: which volume is mounted, how full it is, and whether the drill's timer is stopped."""

    def __init__(self, home: Path, blind: str = "") -> None:
        self.home = home
        self.blind = blind
        self.volume = ""
        self.full = self.stopped = False
        self.appender, self.channel = _Appender(), _Channel()
        self.commands: list[list[str]] = []

    def run(self, argv: Sequence[str]) -> None:
        self.commands.append(list(argv))
        if "mount" in argv:
            self.volume = argv[-1]
        elif "umount" in argv:
            self.volume = ""
        elif argv[0] == "fallocate":
            Path(argv[-1]).touch()
            self.full = True
        elif argv[:3] == ["systemctl", "--user", "stop"]:
            self.stopped = True
        elif argv[:3] == ["systemctl", "--user", "disable"]:
            self.stopped = False

    def read(self, host_name: str, overlay_file: str) -> tuple[ModelDiskAlarm, ...]:
        def usage(path: str) -> Usage:
            self.full = self.full and (Path(self.volume) / "filler").exists()
            used = 90 if path == self.volume and self.full else 10
            return Usage(100 * 1024**3, used * 1024**3, (100 - used) * 1024**3)

        mounted = f"/dev/loop9 {self.volume} ext4 rw 0 0\n" if self.volume else ""
        dead = ((f"{UNIT}.service", ("timer-stopped",)),) if self.stopped else ()
        alarms = (
            HandlerLabDiskWatermark(
                usage=usage,
                now=lambda: NOW,
                home=self.home,
                inode_appender=self.appender,
                open_channel=lambda _timeout: self.channel,
                cleanup_units=lambda: dead,
                mounts=lambda: MOUNTS.replace("/dev/nvme2n1p1", "tmpfs") + mounted,
            )
            .handle(
                ModelLabDiskWatermarkRequest(
                    host_name=host_name, overlay_file=overlay_file
                )
            )
            .disk_alarms
        )
        return tuple(a for a in alarms if not self.blind or self.blind not in a.key)


def _drill(home: Path, lab: _Lab) -> ModelDiskDrillResult:
    settings = load_drill().model_copy(
        update={
            "state_folder": str(home / ".local/state/onex/disk-drill"),
            "unit_folder": str(home / ".config/systemd/user"),
        }
    )
    return DiskAlarmDrill(settings, lab.read, lab.run).drill(_row())


def test_disk_drill_every_fault_reaches_the_ledger_and_the_channel(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    result = _drill(tmp_path, lab)
    assert [step.key.split(":")[0] for step in result.steps] == [
        "undeclared",
        "mark",
        "cleanup",
    ]
    assert result.passed, result
    assert len(lab.appender.rows) == 3
    # Each fault is posted once, and once more when its repair is read.
    assert [post.split(":")[1] for post in lab.channel.posts] == [
        "rotating_light",
        "white_check_mark",
    ] * 3
    assert not (tmp_path / ".local/state/onex/disk-drill").exists()
    assert list((tmp_path / ".config/systemd/user").iterdir()) == []
    assert lab.volume == ""


@pytest.mark.parametrize("blind", ["undeclared", "mark", "cleanup"])
def test_disk_drill_fails_when_one_fault_passes_unnoticed(
    tmp_path: Path, blind: str
) -> None:
    lab = _Lab(tmp_path, blind=blind)
    result = _drill(tmp_path, lab)
    assert not result.passed
    assert [s.raised for s in result.steps].count(False) == 1


def test_disk_drill_fails_when_the_channel_refuses(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.channel.delivered = False
    result = _drill(tmp_path, lab)
    assert not result.passed
    assert "channel_not_found" in result.steps[0].note


# ----------------------------------------------------------------- what the drill relies on


def test_a_volume_bound_twice_is_declared_once_and_boot_and_snaps_are_no_data() -> None:
    assert undeclared_volume_faults("h", MOUNTS, ["/", "/data"]) == []
    (fault,) = undeclared_volume_faults("h", MOUNTS, ["/"])
    assert fault.key == "undeclared:/data"


def _systemctl(timer: dict[str, str], result: str, invocation: str) -> object:
    def run(argv: Sequence[str], **_: object) -> subprocess.CompletedProcess[str]:
        shown = {
            "onex-retention-cleanup.service": {
                "ActiveState": "failed",
                "InvocationID": invocation,
                "Result": result,
            },
            "onex-retention-cleanup.timer": timer,
        }
        out = "onex-retention-cleanup.service enabled\n"
        if "show" in argv:
            out = "".join(f"{k}={v}\n" for k, v in shown[argv[-1]].items())
        return subprocess.CompletedProcess(
            list(argv), 0, "" if "cat" in argv else out, ""
        )

    return run


@pytest.mark.parametrize(
    ("active", "file", "dead"),
    [
        ("inactive", "enabled", True),
        ("active", "enabled", False),
        # Switched off on purpose, not stopped.
        ("inactive", "disabled", False),
    ],
)
def test_a_stopped_timer_is_a_dead_unit(active: str, file: str, dead: bool) -> None:
    run = _systemctl({"ActiveState": active, "UnitFileState": file}, "success", "a")
    found = check_cleanup_units(run=run)  # type: ignore[arg-type]
    assert found == (
        (("onex-retention-cleanup.service", ("timer-stopped",)),) if dead else ()
    )


def test_a_unit_that_fails_every_run_is_found_dead_by_the_scheduled_reading(
    tmp_path: Path,
) -> None:
    timer = {"ActiveState": "active", "UnitFileState": "enabled"}
    history = tmp_path / "runs.json"
    found = ()
    for invocation in ("a", "b", "c"):
        found = check_cleanup_units(
            run=_systemctl(timer, "exit-code", invocation),  # type: ignore[arg-type]
            history_path=history,
            record_history=True,
        )
    assert found == (("onex-retention-cleanup.service", ("failed-last-3",)),)
    assert last_runs(history) == {"onex-retention-cleanup.service": ("c", "exit-code")}


# ------------------------------------------------------------------------- the daily verdict

RULES = disk_day.load_rules()
GOOD = ModelDiskDay(
    readings=288, worst={"/": 60.0}, good_units=("onex-disk-gc.service",)
)


def _judge(
    earlier: dict[str, bool] | None = None, **hosts: ModelDiskDay | None
) -> ModelDiskDayVerdict:
    return disk_day.judge("2026-12-22", hosts, RULES, earlier or {})


def test_daily_disk_verdict_is_green_only_when_every_host_was_fine() -> None:
    assert _judge(a=GOOD, b=GOOD).green


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (None, "b was not read"),
        (ModelDiskDay(), "b has 0 readings"),
        (GOOD.model_copy(update={"readings": 143}), "b has 143 readings"),
        (
            GOOD.model_copy(update={"past_mark": ("/",), "worst": {"/": 86.2}}),
            "/ on b was past its mark, 86% used",
        ),
        (
            GOOD.model_copy(update={"failed_units": ("onex-temp-retention.service",)}),
            "onex-temp-retention.service on b had no good run",
        ),
        (
            GOOD.model_copy(update={"dead_units": ("onex-disk-gc.service",)}),
            "onex-disk-gc.service on b had no good run",
        ),
    ],
)
def test_daily_disk_verdict_is_red_with_the_reason(
    bad: ModelDiskDay | None, reason: str
) -> None:
    verdict = _judge(a=GOOD, b=bad)
    assert not verdict.green
    assert reason in verdict.reasons[0]
    assert verdict.days_green == 0


def test_daily_disk_verdict_a_failed_run_followed_by_a_good_one_is_green() -> None:
    assert _judge(a=GOOD.model_copy(update={"failed_units": GOOD.good_units})).green


def test_daily_disk_verdict_the_week_stays_red_until_seven_days_in_a_row() -> None:
    six = {f"2026-12-{day}": True for day in range(16, 22)}
    assert _judge(six, a=GOOD).week_green
    assert not _judge({**six, "2026-12-18": False}, a=GOOD).week_green
    # A day without a verdict breaks the row as a red one does.
    gap = {day: ok for day, ok in six.items() if day != "2026-12-20"}
    assert _judge(gap, a=GOOD).days_green == 2


def test_daily_disk_verdict_is_written_once_and_again_after_a_refused_row(
    tmp_path: Path,
) -> None:
    settings = ModelDayVerdictSettings(
        hosts=("pool-a", "pool-b"),
        read_command=("cat", str(tmp_path / "{file}")),
        timeout_seconds=5,
        ticket="OMN-28174",
    )
    reading_file = tmp_path / "state/pool-a.json"
    appender, channel = _Appender(), _Channel()

    def run() -> ModelDiskDayVerdict | None:
        return disk_day.run_day_verdict(
            settings,
            "lab-disk-watermark",
            RULES,
            now=NOW,
            read=disk_day.read_host_days(settings, "pool-a", reading_file, tmp_path),
            state_file=tmp_path / "state/verdicts.json",
            appender=appender,
            channel=channel,
        )

    text = ModelDiskDays(days={"2026-12-22": GOOD}).model_dump_json()
    reading_file.parent.mkdir()
    disk_day.day_file(reading_file).write_text(text)
    appender.status = "refused"
    # The other host has no file yet, and the row was refused: the day stays open.
    assert (verdict := run()) is not None
    assert verdict.reasons == ("pool-b was not read",)
    appender.status = "accepted"
    (tmp_path / "state/pool-b.json.days.json").write_text(text)
    assert (verdict := run()) is not None
    assert verdict.green
    assert run() is None
    (row,) = appender.rows
    assert "| disk-day=2026-12-22 | verdict=green | days-green=1 | week=red |" in row
    assert channel.posts == []


def _reading(level: str, used: float) -> ModelLabDiskWatermarkGrowthReading:
    return ModelLabDiskWatermarkGrowthReading(
        host_name="pool-a",
        read_at="x",
        level=level,  # type: ignore[arg-type]
        paged=level == "page",
        reading_file="x",
        written=True,
        volumes=(
            ModelVolumeReading(
                path="/",
                total_bytes=1,
                free_bytes=1,
                used_percent=used,
                warn_percent=80,
                page_percent=85,
                level=level,  # type: ignore[arg-type]
            ),
        ),
    )


def test_the_day_keeps_its_worst_reading_and_counts_each_run_once(
    tmp_path: Path,
) -> None:
    file = tmp_path / "days.json"
    first = {"u": ("a", "exit-code")}
    # The last run at the first reading belongs to an earlier day.
    assert (
        disk_day.note_day(
            file, NOW, _reading("page", 86.0), (), first, RULES
        ).failed_units
        == ()
    )
    later = NOW + timedelta(minutes=5)
    day = disk_day.note_day(
        file, later, _reading("ok", 70.0), (), {"u": ("b", "success")}, RULES
    )
    assert (day.readings, day.worst, day.past_mark) == (2, {"/": 86.0}, ("/",))
    assert (day.good_units, day.failed_units) == (("u",), ())
    for number in range(1, 12):
        disk_day.note_day(
            file, NOW + timedelta(days=number), _reading("ok", 1.0), (), {}, RULES
        )
    kept = disk_day.parse_days(file.read_text())
    assert kept is not None
    assert len(kept.days) == RULES.keep_days
