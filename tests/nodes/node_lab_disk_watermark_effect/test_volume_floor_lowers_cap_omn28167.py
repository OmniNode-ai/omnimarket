# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A volume under its free floor lowers the host's lane cap and says which volume and which cap (OMN-28167, AC136)."""

from __future__ import annotations

import importlib
import importlib.util
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    LaneCapSettingsStore,
    Usage,
    load_volume_floor,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_ports import (
    LaneCap,
    LaneCapStoreError,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkGrowthReading,
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 21, 11, 0, 0, tzinfo=UTC)
GIB = 1024**3


@pytest.fixture(autouse=True)
def _no_volume_floor() -> None:
    """These tests hold the real floor, unlike the rest of the folder."""


class _Appender:
    def __init__(self) -> None:
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


class _CapStore:
    """The host's lane cap in the settings store: a write is refused on a revision the store has moved past."""

    def __init__(self, cap: int | None = 16) -> None:
        self.cap = cap
        self.revision = 7
        self.writes: list[tuple[str, int, int]] = []
        self.unreadable = ""
        self.refusal = ""

    def read(self, host_name: str) -> LaneCap:
        if self.unreadable:
            raise LaneCapStoreError(self.unreadable)
        return LaneCap(cap=self.cap, revision=self.revision)

    def set(self, host_name: str, cap: int, expected_revision: int) -> None:
        if self.refusal or expected_revision != self.revision:
            raise LaneCapStoreError(self.refusal or "the store moved")
        self.writes.append((host_name, cap, expected_revision))
        self.cap = cap
        self.revision += 1


class _Host:
    """One host with two 1000 GiB volumes; a test moves the clock and each volume's free space."""

    def __init__(self, home: Path, floor: dict[str, Any] | None = None) -> None:
        self.home = home
        self.at = START
        self.free = {"/": 500, "/data": 500}
        self.appender: _Appender | None = _Appender()
        self.store = _CapStore()
        self.overlay = home / "overlay.yaml"
        document: dict[str, Any] = {
            "hosts": [
                {
                    "name": "host-a",
                    "scheduler": "systemd-user",
                    "reading_file": "$HOME/host-a.json",
                    "admission_floor_gb": 5,
                    "volumes": [
                        {"path": path, "warn_percent": 98, "page_percent": 99}
                        for path in self.free
                    ],
                }
            ]
        }
        if floor is not None:
            document["volume_floor"] = floor
        self.overlay.write_text(yaml.safe_dump(document))

    def tick(
        self, *, minutes: float = 5, dry_run: bool = False, **free: int
    ) -> ModelLabDiskWatermarkGrowthReading:
        self.at += timedelta(minutes=minutes)
        self.free.update({"/" if k == "root" else f"/{k}": v for k, v in free.items()})
        handler = HandlerLabDiskWatermark(
            usage=lambda p: Usage(
                1000 * GIB, (1000 - self.free[p]) * GIB, self.free[p] * GIB
            ),
            now=lambda: self.at,
            home=self.home,
            inodes=lambda _p: InodeUsage(100, 90),
            inode_appender=self.appender,
            cleanup_units=lambda: (),
            cap_store=self.store,
        )
        return handler.handle(
            ModelLabDiskWatermarkRequest(
                host_name="host-a", overlay_file=str(self.overlay), dry_run=dry_run
            )
        )


def test_the_contract_floor_is_fifty_gb() -> None:
    assert load_volume_floor().free_floor_gb == 50


def test_a_volume_above_the_floor_changes_nothing(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    assert host.tick(data=50).disk_alarms == ()
    assert host.store.writes == []
    assert host.appender.rows == []


def test_a_volume_under_the_floor_lowers_the_cap_and_says_which(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    (alarm,) = host.tick(data=31).disk_alarms
    assert host.store.writes == [("host-a", 12, 7)]
    assert "/data on host-a has 31 GiB free, under the 50 GiB floor" in alarm.text
    assert "lane cap of host-a lowered from 16 to 12" in alarm.text
    (row,) = host.appender.rows
    assert alarm.text in row


def test_the_next_step_waits_and_stops_at_the_minimum(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.tick(data=31)
    for _ in range(5):
        host.tick()
    assert [cap for _, cap, _ in host.store.writes] == [12]
    assert len(host.appender.rows) == 1
    for _ in range(6):
        host.tick(minutes=61)
    assert [cap for _, cap, _ in host.store.writes] == [12, 8, 4, 2]
    assert "lowered from 4 to 2" in host.appender.rows[3]
    assert len(host.appender.rows) == 5
    assert "already at the minimum of 2" in host.appender.rows[4]


def test_a_recovered_volume_does_not_raise_the_cap_or_step_again_early(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    host.tick(data=31)
    host.tick(data=200)
    (alarm,) = host.tick(data=40).disk_alarms
    assert [cap for _, cap, _ in host.store.writes] == [12]
    assert "not lowered again" in alarm.text


def test_the_store_value_sets_the_floor_and_the_step(tmp_path: Path) -> None:
    host = _Host(tmp_path, floor={"free_floor_gb": 120, "cap_step": 10})
    host.tick(root=100)
    assert [cap for _, cap, _ in host.store.writes] == [6]
    assert "under the 120 GiB floor" in host.appender.rows[0]


@pytest.mark.parametrize("fault", ["unreadable", "refusal"])
def test_a_cap_that_cannot_be_written_is_said_and_tried_again(
    tmp_path: Path, fault: str
) -> None:
    host = _Host(tmp_path)
    setattr(host.store, fault, "no answer from the store")
    (alarm,) = host.tick(data=31).disk_alarms
    assert "lane cap of host-a not lowered: no answer from the store" in alarm.text
    assert host.store.writes == []
    setattr(host.store, fault, "")
    host.tick()
    assert [cap for _, cap, _ in host.store.writes] == [12]
    assert "lowered from 16 to 12" in host.appender.rows[-1]


def test_a_host_with_no_stored_cap_is_said(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.store.cap = None
    (alarm,) = host.tick(data=31).disk_alarms
    assert "no lane cap is stored" in alarm.text
    assert host.store.writes == []


def test_a_dry_run_lowers_nothing(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.tick(data=31, dry_run=True)
    assert host.store.writes == []
    assert host.appender.rows == []


def test_the_settings_command_declares_the_floor() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[3]
            / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    paths = [
        spec.resolve("volume_floor")
        for spec in load_settable_settings(contract)
        if spec.overlay_id == "node_lab_disk_watermark_effect"
    ]
    assert "volume_floor" in paths


def test_the_store_adapter_reads_the_host_row_and_writes_on_its_revision() -> None:
    calls: list[list[str]] = []
    exit_code = [0]

    def run(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, exit_code[0], "", "moved | twice\n")

    record = {
        "revision": 7,
        "document": {"hosts": [{"name": "host-a", "cap": 16}, {"name": "host-b"}]},
    }
    store = LaneCapSettingsStore(read_record=lambda _o, _t: record, run_setter=run)
    assert store.read("host-a") == LaneCap(cap=16, revision=7)
    assert store.read("host-b").cap is None
    with pytest.raises(LaneCapStoreError, match="no one lab_hosts row"):
        store.read("host-c")
    store.set("host-a", 12, 7)
    argv = calls[0]
    assert argv[argv.index("--key") + 1] == "hosts.host-a.cap"
    assert argv[argv.index("--value-json") + 1] == "12"
    assert argv[argv.index("--expect-revision") + 1] == "7"
    exit_code[0] = 75
    with pytest.raises(LaneCapStoreError, match="exited 75: moved / twice"):
        store.set("host-a", 8, 8)


def test_a_volume_no_larger_than_the_floor_is_not_judged(tmp_path: Path) -> None:
    host = _Host(tmp_path, floor={"free_floor_gb": 1000})
    assert host.tick(data=31).disk_alarms == ()
    assert host.store.writes == []


def test_a_run_with_no_ledger_route_lowers_nothing(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    host.appender = None
    host.tick(data=31)
    assert host.store.writes == []


class _SettingsTable:
    """The settings table a host process reads, holding one lab_hosts record."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, Any]:
        self.asked.append(overlay_id)
        return {
            "revision": 7,
            "document": {"hosts": [{"name": "host-a", "cap": 16}]},
        }


def test_the_default_read_takes_the_cap_from_the_settings_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = _SettingsTable()
    monkeypatch.setattr(
        "omnimarket.handlers.settings.settings_cli.open_live_settings_table",
        lambda: (table, None),
    )
    assert LaneCapSettingsStore().read("host-a") == LaneCap(cap=16, revision=7)
    assert table.asked == ["lab_hosts"]


@pytest.mark.parametrize("code", [0, 3])
def test_the_default_setter_runs_the_command_and_reports_its_exit(
    tmp_path: Path, code: int
) -> None:
    marker = tmp_path / "ran"
    script = (
        f"import pathlib, sys; pathlib.Path({str(marker)!r}).touch(); sys.exit({code})"
    )
    done = handler_lab_disk_watermark._run_setter([sys.executable, "-c", script], 60)
    assert marker.exists()
    assert done.returncode == code


def test_the_default_setter_arguments_are_taken_by_the_setters_own_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command the store runs names a module that exists, and that module's parser takes every argument."""
    argvs: list[list[str]] = []

    def record(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        argvs.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(handler_lab_disk_watermark.subprocess, "run", record)
    LaneCapSettingsStore().set("host-a", 12, 7)
    monkeypatch.undo()
    ((python, flag, module, *arguments),) = argvs
    assert (python, flag) == (sys.executable, "-m")
    assert importlib.util.find_spec(f"{module}.__main__") is not None
    setter = importlib.import_module(f"{module}.runtime_overlay_setting_set")
    requests: list[Any] = []

    async def run(request: Any, *_args: Any) -> Any:
        requests.append(request)
        return SimpleNamespace(model_dump_json=lambda: "{}")

    monkeypatch.setattr(setter, "load_structured_overlay", lambda *_a, **_k: None)
    monkeypatch.setattr(setter, "_run", run)
    assert setter.main(arguments) == 0
    (request,) = requests
    assert (request.overlay_id, request.key, request.value) == (
        "lab_hosts",
        "hosts.host-a.cap",
        12,
    )
    assert (request.expected_revision, request.actor) == (
        7,
        "node_lab_disk_watermark_effect",
    )
