# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: every graphics card's power, heat, link state and Xid events are recorded, with an alarm on Xid 79.

The fixtures are the shapes a lab host answered after a card fell off the bus: nvidia-smi exits 0, names the lost card in
an error line, sysfs reads its link speed as Unknown with width 63, and the kernel journal holds Xid 79 then Xid 154.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.nodes.node_host_thermal_observe_effect.handlers.handler_host_gpu_watch import (
    GpuWatchPorts,
    HandlerHostGpuWatch,
    gpu_watch_config,
)
from omnimarket.nodes.node_host_thermal_observe_effect.models.model_host_gpu_watch import (
    ModelHostGpuWatchRequest,
)

pytestmark = pytest.mark.unit

BOOT = "0e4638de-9ee1-42b4-86b4-1bd1aaa4040e"
BOOT_HEX = BOOT.replace("-", "")
HEALTHY = "0, 00000000:01:00.0, Card A, 39, N/A, 16.10, 450.00, P8, 0, 7, 15, 0x0000000000000000\n"
SECOND = "1, 00000000:03:00.0, Card B, 71, 80, 310.00, 350.00, P2, 55, 99, 20000, 0x0000000000000004\n"
LOST = "Unable to determine the device handle for GPU1: 0000:03:00.0: Unknown Error\n"


def xid_line(pci: str, code: int, mono: int, boot: str = BOOT_HEX) -> str:
    return json.dumps(
        {
            "MESSAGE": f"NVRM: Xid (PCI:{pci}): {code}, GPU has fallen off the bus.",
            "_BOOT_ID": boot,
            "__MONOTONIC_TIMESTAMP": str(mono),
            "__REALTIME_TIMESTAMP": "1798755169567819",
        }
    )


class Host:
    """A fake host: its sysfs and proc trees, and what nvidia-smi and journalctl answer."""

    def __init__(self, root: Path) -> None:
        self.sys = root / "sys"
        self.proc = root / "proc"
        self.smi = HEALTHY + SECOND
        self.journal: list[str] = []
        self.journal_rc = 0
        self.calls: list[list[str]] = []
        boot = self.proc / "sys/kernel/random/boot_id"
        boot.parent.mkdir(parents=True)
        boot.write_text(BOOT + "\n")
        self.device("0000:01:00.0", "32.0 GT/s PCIe", "8")
        self.device("0000:03:00.0", "16.0 GT/s PCIe", "4")
        self.device("0000:01:00.1", "32.0 GT/s PCIe", "8", klass="0x040300")

    def device(self, pci: str, speed: str, width: str, klass: str = "0x030000") -> None:
        folder = self.sys / "bus/pci/devices" / pci
        folder.mkdir(parents=True, exist_ok=True)
        for name, value in (
            ("vendor", "0x10de"),
            ("class", klass),
            ("current_link_speed", speed),
            ("current_link_width", width),
            ("max_link_speed", "32.0 GT/s PCIe"),
            ("max_link_width", "16"),
        ):
            (folder / name).write_text(value + "\n")

    def run(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "nvidia-smi":
            return subprocess.CompletedProcess(argv, 0, self.smi, "")
        out = "".join(line + "\n" for line in self.journal)
        err = "Failed to open journal" if self.journal_rc else ""
        if not out and not err:
            return subprocess.CompletedProcess(argv, 1, "", "")  # --grep found nothing
        return subprocess.CompletedProcess(argv, self.journal_rc, out, err)


class Alarm:
    def __init__(self) -> None:
        self.raises: list[tuple[str, str]] = []
        self.clears: list[str] = []
        self.failure = ""

    def raised(self, subject: str, detail: str) -> str:
        self.raises.append((subject, detail))
        return self.failure

    def cleared(self, subject: str, detail: str) -> str:
        self.clears.append(subject)
        return self.failure


class Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 12, 31, 22, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at

    def step(self, seconds: int = 5) -> None:
        self.at += timedelta(seconds=seconds)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path / "host")


class Container:
    """Stands for the ONEX container: it holds the ports the test registered."""

    def __init__(self, ports: GpuWatchPorts) -> None:
        self.ports = ports

    def get_service_optional(self, _: type) -> GpuWatchPorts:
        return self.ports


def watch(
    host: Host, alarm: Alarm | None, clock: Clock, run: Any = None, **config: float
) -> HandlerHostGpuWatch:
    ports = GpuWatchPorts(
        sys_root=host.sys,
        proc_root=host.proc,
        run=run or host.run,
        now=clock,
        alarm=alarm,
        config={**gpu_watch_config(), **config},
    )
    return HandlerHostGpuWatch(cast("ModelONEXContainer", Container(ports)))


def request(tmp_path: Path, **kw: Any) -> ModelHostGpuWatchRequest:
    return ModelHostGpuWatchRequest(host="lab-a", state_dir=tmp_path / "state", **kw)


def rows(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_sample_records_power_heat_and_link_state_of_every_card(
    host: Host, tmp_path: Path
) -> None:
    result = watch(host, Alarm(), Clock()).handle(request(tmp_path))

    (row,) = rows(tmp_path / "state" / "gpu.jsonl")
    assert row["host"] == "lab-a"
    assert row["at"] == "2026-12-31T22:00:00Z"
    first, second = row["cards"]
    assert (first["pci"], first["present"], first["temp_c"]) == (
        "0000:01:00.0",
        True,
        39.0,
    )
    assert first["temp_mem_c"] is None
    assert (first["power_w"], first["power_limit_w"], first["pstate"]) == (
        16.1,
        450.0,
        "P8",
    )
    assert (second["temp_c"], second["temp_mem_c"], second["util_pct"]) == (
        71.0,
        80.0,
        99.0,
    )
    assert second["event_reasons"] == "0x0000000000000004"
    assert (second["link_speed"], second["link_width"]) == ("16.0 GT/s PCIe", 4)
    assert (second["link_max_speed"], second["link_max_width"]) == (
        "32.0 GT/s PCIe",
        16,
    )
    assert result.alarm == "ok"
    assert result.errors == ()


def test_a_card_that_fell_off_the_bus_is_recorded_as_lost_and_the_other_is_still_read(
    host: Host, tmp_path: Path
) -> None:
    host.smi = LOST + HEALTHY
    host.device("0000:03:00.0", "Unknown", "63")

    result = watch(host, Alarm(), Clock()).handle(request(tmp_path))

    cards = {card.pci: card for card in result.cards}
    assert cards["0000:01:00.0"].present
    assert cards["0000:01:00.0"].temp_c == 39.0
    lost = cards["0000:03:00.0"]
    assert not lost.present
    assert (lost.temp_c, lost.power_w) == (None, None)
    assert "Unknown Error" in (lost.error or "")
    assert (lost.link_speed, lost.link_width) == ("Unknown", 63)


def test_a_card_query_that_hangs_marks_every_card_unread(
    host: Host, tmp_path: Path
) -> None:
    def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] == "nvidia-smi":
            raise subprocess.TimeoutExpired(argv, 10)
        return host.run(argv, **kw)

    handler = watch(host, Alarm(), Clock(), run=run)
    result = handler.handle(request(tmp_path))

    assert [card.present for card in result.cards] == [False, False]
    assert any("nvidia-smi" in error for error in result.errors)


def test_xid_79_is_recorded_once_and_raises_one_alarm_for_the_card(
    host: Host, tmp_path: Path
) -> None:
    alarm, clock = Alarm(), Clock()
    host.journal = [xid_line("0000:03:00", 79, 100), xid_line("0000:01:00", 154, 101)]
    handler = watch(host, alarm, clock)

    first = handler.handle(request(tmp_path))
    clock.step()
    second = handler.handle(request(tmp_path))

    assert [(x.pci, x.code) for x in first.new_xids] == [
        ("0000:03:00.0", 79),
        ("0000:01:00.0", 154),
    ]
    assert second.new_xids == ()
    assert first.alarm == second.alarm == "alarm"
    assert [subject for subject, _ in alarm.raises] == ["lab-a:0000:03:00.0"]
    assert "Xid 79" in alarm.raises[0][1]
    assert [r["code"] for r in rows(tmp_path / "state" / "xid.jsonl")] == [79, 154]


def test_a_restarted_watcher_does_not_record_an_old_xid_again(
    host: Host, tmp_path: Path
) -> None:
    host.journal = [xid_line("0000:03:00", 79, 100)]
    watch(host, Alarm(), Clock()).handle(request(tmp_path))
    alarm = Alarm()

    result = watch(host, alarm, Clock()).handle(request(tmp_path))

    assert result.new_xids == ()
    assert alarm.raises == []
    assert result.alarm == "alarm"
    assert len(rows(tmp_path / "state" / "xid.jsonl")) == 1


def test_an_alarm_that_did_not_get_out_is_sent_again_after_a_minute(
    host: Host, tmp_path: Path
) -> None:
    alarm, clock = Alarm(), Clock()
    alarm.failure = "channel refused"
    host.journal = [xid_line("0000:03:00", 79, 100)]
    handler = watch(host, alarm, clock)

    first = handler.handle(request(tmp_path))
    clock.step()
    handler.handle(request(tmp_path))
    clock.step(60)
    alarm.failure = ""
    handler.handle(request(tmp_path))
    clock.step(60)
    handler.handle(request(tmp_path))

    assert first.alarm_failure == "channel refused"
    assert len(alarm.raises) == 2


def test_an_xid_79_of_an_earlier_boot_is_raised_once_and_cleared_on_the_next_sample(
    host: Host, tmp_path: Path
) -> None:
    alarm, clock = Alarm(), Clock()
    host.journal = [xid_line("0000:03:00", 79, 100, boot="a" * 32)]
    handler = watch(host, alarm, clock)

    first = handler.handle(request(tmp_path))
    clock.step()
    second = handler.handle(request(tmp_path))

    assert (first.alarm, second.alarm) == ("alarm", "ok")
    assert len(alarm.raises) == 1
    assert alarm.clears == ["lab-a:0000:03:00.0"]


def test_an_undelivered_earlier_boot_alarm_is_retried_before_it_is_cleared(
    host: Host, tmp_path: Path
) -> None:
    alarm, clock = Alarm(), Clock()
    alarm.failure = "channel refused"
    host.journal = [xid_line("0000:03:00", 79, 100, boot="a" * 32)]
    handler = watch(host, alarm, clock)

    first = handler.handle(request(tmp_path))
    clock.step()
    second = handler.handle(request(tmp_path))
    clock.step(60)
    third = handler.handle(request(tmp_path))
    alarm.failure = ""
    clock.step(60)
    fourth = handler.handle(request(tmp_path))
    clock.step()
    fifth = handler.handle(request(tmp_path))

    assert first.alarm_failure == "channel refused"
    assert (first.alarm, second.alarm, third.alarm, fourth.alarm) == (
        "alarm",
        "alarm",
        "alarm",
        "alarm",
    )
    assert len(alarm.raises) == 3
    assert alarm.raises[0][1] == alarm.raises[1][1] == alarm.raises[2][1]
    assert fifth.alarm == "ok"
    assert alarm.clears == ["lab-a:0000:03:00.0"]


def test_an_undelivered_alarm_is_retried_after_a_reboot_before_it_is_cleared(
    host: Host, tmp_path: Path
) -> None:
    alarm, clock = Alarm(), Clock()
    alarm.failure = "channel refused"
    host.journal = [xid_line("0000:03:00", 79, 100)]
    handler = watch(host, alarm, clock)

    first = handler.handle(request(tmp_path))
    (host.proc / "sys/kernel/random/boot_id").write_text("b" * 32 + "\n")
    host.journal = []
    clock.step(60)
    alarm.failure = ""
    second = handler.handle(request(tmp_path))
    clock.step()
    third = handler.handle(request(tmp_path))

    assert first.alarm_failure == "channel refused"
    assert second.alarm == "alarm"
    assert len(alarm.raises) == 2
    assert alarm.raises[0][1] == alarm.raises[1][1]
    assert third.alarm == "ok"
    assert alarm.clears == ["lab-a:0000:03:00.0"]


def test_the_alarm_clears_after_the_host_has_booted_again(
    host: Host, tmp_path: Path
) -> None:
    host.journal = [xid_line("0000:03:00", 79, 100)]
    watch(host, Alarm(), Clock()).handle(request(tmp_path))
    (host.proc / "sys/kernel/random/boot_id").write_text("b" * 32 + "\n")
    alarm = Alarm()

    result = watch(host, alarm, Clock()).handle(request(tmp_path))

    assert result.alarm == "ok"
    assert alarm.clears == ["lab-a:0000:03:00.0"]


def test_an_unreadable_journal_neither_raises_nor_clears(
    host: Host, tmp_path: Path
) -> None:
    host.journal = [xid_line("0000:03:00", 79, 100)]
    watch(host, Alarm(), Clock()).handle(request(tmp_path))
    host.journal_rc = 1
    alarm = Alarm()

    result = watch(host, alarm, Clock()).handle(request(tmp_path))

    assert result.alarm == "indeterminate"
    assert (alarm.raises, alarm.clears) == ([], [])
    assert any("journalctl" in error for error in result.errors)


def test_the_first_read_looks_back_and_later_reads_only_look_at_the_latest_seconds(
    host: Host, tmp_path: Path
) -> None:
    clock = Clock()
    handler = watch(host, Alarm(), clock, backfill_hours=48)
    now = int(clock.at.timestamp())

    handler.handle(request(tmp_path))
    clock.step()
    handler.handle(request(tmp_path))

    since = [
        next(a for a in call if a.startswith("--since="))
        for call in host.calls
        if call[0] == "journalctl"
    ]
    assert since == [f"--since=@{now - 48 * 3600}", f"--since=@{now - 60}"]


def test_the_series_rotates_and_never_grows_past_its_bound(
    host: Host, tmp_path: Path
) -> None:
    handler = watch(host, Alarm(), Clock(), series_max_bytes=1500, series_files=3)

    for _ in range(12):
        handler.handle(request(tmp_path))

    files = sorted(p.name for p in (tmp_path / "state").glob("gpu.jsonl*"))
    assert files == ["gpu.jsonl", "gpu.jsonl.1", "gpu.jsonl.2"]
    for name in files:
        assert (tmp_path / "state" / name).stat().st_size <= 1500 + 1500


def test_a_dry_run_writes_nothing_and_raises_nothing(
    host: Host, tmp_path: Path
) -> None:
    alarm = Alarm()
    host.journal = [xid_line("0000:03:00", 79, 100)]

    result = watch(host, alarm, Clock()).handle(request(tmp_path, dry_run=True))

    assert result.alarm == "alarm"
    assert alarm.raises == []
    assert not (tmp_path / "state").exists()


def test_a_line_cut_off_by_a_power_loss_does_not_stop_the_watcher(
    host: Host, tmp_path: Path
) -> None:
    host.journal = [xid_line("0000:03:00", 79, 100)]
    watch(host, Alarm(), Clock()).handle(request(tmp_path))
    with (tmp_path / "state" / "xid.jsonl").open("a") as torn:
        torn.write('{"boot_id":"0e4')

    result = watch(host, Alarm(), Clock()).handle(request(tmp_path))

    assert result.alarm == "alarm"
    assert result.new_xids == ()


def test_a_failed_journal_read_is_asked_again_from_the_same_point(
    host: Host, tmp_path: Path
) -> None:
    clock = Clock()
    handler = watch(host, Alarm(), clock, backfill_hours=48)
    now = int(clock.at.timestamp())

    host.journal_rc = 1
    handler.handle(request(tmp_path))
    clock.step()
    host.journal_rc = 0
    handler.handle(request(tmp_path))

    since = [call[2] for call in host.calls if call[0] == "journalctl"]
    assert since == [f"--since=@{now - 48 * 3600}", f"--since=@{now + 5 - 48 * 3600}"]


def test_a_card_that_leaves_the_bus_tree_is_still_named_as_lost_after_a_restart(
    host: Host, tmp_path: Path
) -> None:
    watch(host, Alarm(), Clock()).handle(request(tmp_path))
    shutil.rmtree(host.sys / "bus/pci/devices/0000:03:00.0")
    host.smi = HEALTHY

    result = watch(host, Alarm(), Clock()).handle(request(tmp_path))

    cards = {card.pci: card for card in result.cards}
    assert sorted(cards) == ["0000:01:00.0", "0000:03:00.0"]
    assert not cards["0000:03:00.0"].present
    assert cards["0000:03:00.0"].link_speed is None


def test_a_host_with_no_graphics_card_reads_clean(tmp_path: Path) -> None:
    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] == "nvidia-smi":
            raise FileNotFoundError(argv[0])
        return subprocess.CompletedProcess(argv, 1, "", "")

    empty = Host(tmp_path / "empty")
    shutil.rmtree(empty.sys)
    handler = watch(empty, None, Clock(), run=run)
    result = handler.handle(request(tmp_path))

    assert (result.cards, result.errors, result.alarm) == ((), (), "ok")
