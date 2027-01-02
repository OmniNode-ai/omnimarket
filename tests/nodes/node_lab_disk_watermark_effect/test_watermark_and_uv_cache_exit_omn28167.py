# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise both scheduled commands with their actual handlers and isolated effects."""

from __future__ import annotations

import json
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect import (
    runtime_host_retention_tick as tick,
)
from omnimarket.nodes.node_host_retention_effect.handlers import (
    host_retention_ports as ports,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_lab_disk_watermark_effect import (
    runtime_lab_disk_watermark as watermark,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark as disk,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_ports import (
    InMemoryHostDiskPublisher,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    FakeRunnerRemove,
    FakeUv,
    make_ports,
    overlay_file,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    run as run_retention,
)
from tests.nodes.node_host_retention_effect.test_host_retention import (
    runner_fields,
    uv_fields,
)
from tests.nodes.node_host_retention_effect.test_host_retention_failed_tick_alarm_omn22290 import (
    _Publisher,
)

from .host_disk_inputs import (
    GIB,
    READ_TOPIC,
    handler,
    make_host,
    overlay_document,
    write_overlay,
)
from .host_disk_inputs import NOW as READ_AT
from .test_disk_drill_omn28174 import _Channel
from .test_mark_alarm_before_scan import _Host as MarkHost

pytestmark = pytest.mark.unit


def _run_args(tmp_path: Path) -> list[str]:
    overlay = write_overlay(
        tmp_path, overlay_document(make_host(tmp_path), docker=False)
    )
    return ["run", "--host", "pool-a", "--overlay", str(overlay)]


@pytest.mark.parametrize(("refuse", "code"), [(False, 0), (True, 4)])
def test_reading_and_failed_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refuse: bool,
    code: int,
) -> None:
    publisher = InMemoryHostDiskPublisher(refuse=refuse)
    probe = handler(tmp_path, publisher)
    monkeypatch.setattr(watermark, "HandlerLabDiskWatermark", lambda **_: probe)
    assert watermark.main(_run_args(tmp_path)) == code
    out, err = capsys.readouterr()
    assert json.loads(out)["level"] == "ok"
    assert (tmp_path / "state" / "pool-a.json").is_file()
    if refuse:
        assert "READING-FAILED pool-a: publish_refused" in err
    else:
        assert [topic for topic, _ in publisher.published] == [READ_TOPIC]
        assert "PAGE" not in err


def test_page_goes_directly_without_a_ledger_and_retries_only_failed_delivery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manual = _run_args(tmp_path)
    overlay = disk.load_overlay(manual[-1])
    monkeypatch.setattr(disk, "read_snapshot_overlay", lambda *_: overlay)
    args = ["run", "--host", "pool-a"]
    channel = _Channel(delivered=False)
    publisher = InMemoryHostDiskPublisher()
    probe = handler(tmp_path, publisher, used_bytes=95 * GIB)
    opens: list[float] = []

    def open_channel(timeout: float) -> _Channel:
        opens.append(timeout)
        return channel

    probe.open_channel = open_channel
    monkeypatch.setattr(watermark, "HandlerLabDiskWatermark", lambda **_: probe)
    assert watermark.main(manual) == 0
    assert "PAGE pool-a" in capsys.readouterr().err
    assert opens == []
    assert watermark.main(args) == 5
    err = capsys.readouterr().err
    assert "channel_not_found" in err
    assert "ALARM-UNDELIVERED pool-a: mark:" in err
    channel.delivered = True
    assert watermark.main([*args, "--dry-run"]) == 0
    assert channel.posts == []
    assert opens == [disk.load_disk_alarm().post_timeout_seconds]
    capsys.readouterr()
    for posted in (True, False):
        assert watermark.main(args) == 0
        out, err = capsys.readouterr()
        assert "PAGE pool-a" in err
        assert "no ledger route" in err
        assert json.loads(out)["disk_alarms"][0]["posted"] is posted
    (post,) = channel.posts
    assert "pool-a" in post
    assert "95.0% used" in post
    assert [t for t, _ in publisher.published] == [READ_TOPIC] * 4


def test_a_slow_ledger_cannot_delay_or_duplicate_the_direct_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = make_host(tmp_path)
    document: dict[str, Any] = overlay_document(paths, docker=False)
    volumes = document["hosts"][0]["volumes"]
    volumes.append({**volumes[0], "path": str(paths["worktrees"])})
    args = [
        "run",
        "--host",
        "pool-a",
        "--overlay",
        str(write_overlay(tmp_path, document)),
    ]
    channel = _Channel()
    probe = handler(tmp_path, InMemoryHostDiskPublisher(), used_bytes=95 * GIB)
    probe.open_channel = lambda _timeout: channel
    monkeypatch.setattr(watermark, "HandlerLabDiskWatermark", lambda **_: probe)
    attempts: list[str] = []
    slow = [True]

    class Ledger:
        def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
            assert len(channel.posts) == 2
            attempts.append(rows)
            if slow[0]:
                raise TimeoutError("ledger timed out")
            return ModelAppendOutcome(status="accepted", message=request_id)

    probe.inode_appender = Ledger()
    # Both volumes were told by the channel, so a slow ledger leaves the run green and names its cause.
    assert watermark.main(args) == 0
    assert "append error: ledger timed out" in capsys.readouterr().err
    slow[0] = False
    assert watermark.main(args) == 0
    assert "row written=True" in capsys.readouterr().err
    # A row the ledger did not take is tried again under the same id.
    ids = [row.split(" | ")[4] for row in attempts]
    assert set(ids[:-2]) == set(ids[-2:])
    assert len(set(channel.posts)) == 2


@pytest.mark.parametrize(
    "case",
    [
        "different",
        "wrong_device",
        "unknown",
        "file",
        "busy",
        "matched",
        "empty",
        "extra",
        "invalid",
        "late",
        "error",
        "still_present",
        "uv_error",
        "absent",
    ],
)
def test_runner_folder_is_checked_before_the_scheduled_cache_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    private = tmp_path / "runners" / "1" / "pip"
    shared = tmp_path / "shared" / "pip"
    for root in (private, shared):
        if root == private and case in {"absent", "file"}:
            if case == "file":
                root.parent.mkdir(parents=True)
                root.touch()
            continue
        (root / "wheels").mkdir(parents=True)
        (root / "wheels" / "package").write_bytes(b"data")
    if case == "busy":
        (private / ".evicted").mkdir()
    fields = runner_fields(
        tmp_path,
        0,
        host_root_template=str(tmp_path / "runners" / "{id}" / "pip"),
        container_root=".cache/pip",
    )
    monkeypatch.setenv(
        "ONEX_HOST_RETENTION_OVERLAY",
        overlay_file(tmp_path, **fields, **uv_fields(tmp_path, 1)),
    )
    shared_mount = case in {"different", "busy", "still_present"}
    actual = shared if shared_mount else private
    remover = FakeRunnerRemove(actual)
    uv = FakeUv(size=3 * GIB, after=GIB, fail=case == "uv_error")
    alarms = _Publisher()
    reads: list[str] = []

    def docker(
        argv: list[str], *, timeout_s: float
    ) -> subprocess.CompletedProcess[str]:
        assert timeout_s == 5
        if argv[:2] == ["docker", "top"]:
            if case == "unknown":
                return subprocess.CompletedProcess(argv, 1, "", "runner disappeared")
            busy = case == "busy" and argv[-1] == "pid,args"
            return subprocess.CompletedProcess(
                argv, 0, "1 Runner.Worker" if busy else "1 init", ""
            )
        assert argv[:7] == [
            "docker",
            "exec",
            "--user",
            "runner",
            "ci-runner-1",
            "sh",
            "-c",
        ]
        assert "stat" in argv[7]
        assert argv[8:] == ["sh", ".cache/pip"]
        reads.append(argv[-1])
        if case == "late":
            raise ports.NotFinishedError("docker exec: no answer")
        folder = private if case == "still_present" else actual
        info = folder.stat()
        good = f"{info.st_dev}:{info.st_ino}\n"
        output = {
            "empty": "",
            "extra": good * 2,
            "invalid": "oops\n",
            "wrong_device": f"{info.st_dev + 1}:{info.st_ino}\n",
        }.get(case, good)
        return subprocess.CompletedProcess(
            argv, int(case == "error"), output, "stat refused"
        )

    monkeypatch.setattr(ports, "_run", docker)
    run = HandlerHostRetention(
        now=lambda: NOW,
        ports=make_ports(
            runner_state=ports.DockerCiHostState(5), runner_remove=remover, uv=uv
        ),
    )
    code = tick.main(
        ["--host", "pool-a", "--state-dir", str(tmp_path / "state")], run, alarms
    )
    line: dict[str, Any] = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    failures = {
        "file": "not a directory",
        "empty": "mount",
        "extra": "mount",
        "invalid": "mount",
        "late": "no answer",
        "error": "stat refused",
        "still_present": "still present",
        "uv_error": "uv refused",
    }
    assert code == (3 if case in failures else 0), line
    assert reads == ([] if case in {"absent", "unknown", "file"} else [".cache/pip"])
    assert "uv_cache" in line["classes"]
    assert len(uv.prunes) == (0 if case == "uv_error" else 1)
    if case in failures:
        assert failures[case] in " ".join(line["errors"])
        assert len(alarms.sent) == 1
        assert alarms.sent[0][2]["errors"] == line["errors"]
    else:
        assert line["errors"] == []
        assert alarms.sent == []
    if case == "absent":
        assert str(private) in line["absent"]
    elif case == "file":
        assert private.is_file()
        assert remover.calls == []
    elif case in {"matched", "uv_error"}:
        assert remover.calls == [("ci-runner-1", ".cache/pip/wheels")]
        assert not (private / "wheels").exists()
    elif case != "still_present":
        assert remover.calls == []
        assert remover.requests == []
        assert (private / "wheels" / "package").is_file()
        if case in {"different", "busy", "wrong_device"}:
            runner = next(
                row for row in line["per_class"] if row["class"] == "runner_work"
            )
            assert runner["kept_by_reason"] == {"host_folder_not_mounted": 1}
            assert str(private) in line["left"]
    if case != "still_present":
        assert (shared / "wheels" / "package").is_file()


def test_a_cleared_mark_observes_the_channel_quiet_window(tmp_path: Path) -> None:
    host = MarkHost(tmp_path)
    quiet = timedelta(minutes=disk.load_disk_alarm().post_quiet_minutes)
    host.tick()
    host.tick(used=50)
    assert len(host.channel.posts) == 2
    assert "over: mark " in host.channel.posts[-1]
    host.tick(at=READ_AT + quiet - timedelta(seconds=1))
    assert len(host.channel.posts) == 2
    host.tick(at=READ_AT + quiet)
    assert len(host.channel.posts) == 3
    assert len(host.appender.rows) == 1


@pytest.mark.parametrize("busy", [False, True])
def test_only_the_matching_mount_is_cleaned_in_a_mixed_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, busy: bool
) -> None:
    home = tmp_path / "runner home" / "1"
    matched = home / "tmp"
    private = home / "pip"
    shared = home / ".cache" / "pip"
    for path in (matched, private, shared):
        (path / "entry").mkdir(parents=True)
        (path / "entry" / "file").write_bytes(b"payload")
    (private / ".evicted").mkdir()
    template = tmp_path / "runner home" / "{id}"
    fields = runner_fields(
        tmp_path,
        0,
        host_root_template=str(template / "pip"),
        container_root=".cache/pip",
    )
    mounts = fields["runner_groups"][0]["mounts"]
    mounts.append(
        {
            **mounts[0],
            "host_root_template": str(template / "tmp"),
            "container_root": "tmp",
        }
    )
    calls: list[list[str]] = []

    def docker(
        argv: list[str], *, timeout_s: float
    ) -> subprocess.CompletedProcess[str]:
        if argv[1] == "top":
            running = busy and argv[-1] == "pid,args"
            return subprocess.CompletedProcess(
                argv, 0, "1 Runner.Worker" if running else "1 init", ""
            )
        calls.append(argv[9:])
        return subprocess.run(
            argv[5:],
            env={"HOME": str(home)},
            timeout=timeout_s,
            capture_output=True,
            text=True,
            check=False,
        )

    monkeypatch.setattr(ports, "_run", docker)
    remover = FakeRunnerRemove(matched)
    result = run_retention(
        tmp_path,
        fields,
        ports=make_ports(
            runner_state=ports.DockerCiHostState(5), runner_remove=remover
        ),
    )
    assert calls == [[".cache/pip", "tmp"]]
    assert result.errors == ()
    assert [(k.path, k.reason) for k in result.kept] == [
        (str(private), "host_folder_not_mounted")
    ]
    assert not (matched / "entry").exists()
    assert (private / "entry" / "file").is_file()
    assert (private / ".evicted").is_dir()
    assert (shared / "entry" / "file").is_file()
    assert remover.calls == [("ci-runner-1", "tmp/.evicted" if busy else "tmp/entry")]
    assert bool(remover.requests) is busy


def test_unreadable_runner_is_never_a_cleanup_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = ports.DockerCiHostState(5)

    def top(argv: list[str], *, timeout_s: float) -> subprocess.CompletedProcess[str]:
        assert timeout_s == 5
        assert argv[:4] == ["docker", "top", "runner-a", "-eo"]
        if argv[-1] == "pid,args":
            raise OSError("no process table")
        assert argv[-1] == "pid,etimes,args"
        return subprocess.CompletedProcess(argv, 0, "  \n", "")

    monkeypatch.setattr(ports, "_run", top)
    assert state.is_idle("runner-a") is None
    assert state.between_jobs("runner-a", 1) is False


def test_active_worker_stays_busy_after_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    state = ports.DockerCiHostState(5)

    def top(argv: list[str], *, timeout_s: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "1 3 Runner.Worker\n", "")

    monkeypatch.setattr(ports, "_run", top)
    assert state.is_idle("runner-a") is False
    assert state.between_jobs("runner-a", 1) is False
    assert state.between_jobs("runner-a", 3) is True


@pytest.mark.parametrize("volume_full", [False, True])
def test_a_fault_fails_the_run_only_while_nobody_was_told(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    volume_full: bool,
) -> None:
    """The dead unit is its own fault: the reading succeeded, so its delivered alarm does not fail this run."""
    overlay = disk.load_overlay(_run_args(tmp_path)[-1])
    monkeypatch.setattr(disk, "read_snapshot_overlay", lambda *_: overlay)
    args = ["run", "--host", "pool-a"]
    channel = _Channel(delivered=False)
    probe = handler(
        tmp_path,
        InMemoryHostDiskPublisher(),
        **({"used_bytes": 95 * GIB} if volume_full else {}),
    )
    probe.open_channel = lambda _timeout: channel
    probe.cleanup_units = lambda: (("onex-cleanup-a.service", ("failed-last-3",)),)
    monkeypatch.setattr(watermark, "HandlerLabDiskWatermark", lambda **_: probe)

    assert watermark.main(args) == 5
    channel.delivered = True
    assert watermark.main([*args, "--dry-run"]) == 0
    capsys.readouterr()
    for _posted_now_then_earlier in range(2):
        assert watermark.main(args) == 0
        err = capsys.readouterr().err
        assert "PAGE-CLEANUP-UNITS pool-a: onex-cleanup-a.service" in err
        assert "DISK-ALARM cleanup:onex-cleanup-a.service" in err
    assert len([p for p in channel.posts if "onex-cleanup-a.service" in p]) == 1


@pytest.mark.parametrize("delivered", [True, False])
def test_a_growth_page_is_told_before_the_run_ends_green(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    delivered: bool,
) -> None:
    """A volume near the admission floor but below its page mark has its own alarm: a green exit never hides it."""
    document: dict[str, Any] = overlay_document(make_host(tmp_path), docker=False)
    document["hosts"][0]["growth"] = {
        "page_hours_to_floor": 6,
        "min_span_minutes": 60,
    }
    overlay = disk.load_overlay(str(write_overlay(tmp_path, document)))
    monkeypatch.setattr(disk, "read_snapshot_overlay", lambda *_: overlay)
    channel = _Channel(delivered=delivered)
    used = [20 * GIB]
    at = [READ_AT]
    probe = handler(tmp_path, InMemoryHostDiskPublisher())
    probe.usage = lambda _path: disk.Usage(100 * GIB, used[0], 100 * GIB - used[0])
    probe.now = lambda: at[0]
    probe.open_channel = lambda _timeout: channel
    monkeypatch.setattr(watermark, "HandlerLabDiskWatermark", lambda **_: probe)
    args = ["run", "--host", "pool-a"]
    assert watermark.main(args) == 0
    capsys.readouterr()
    used[0], at[0] = 60 * GIB, READ_AT + timedelta(hours=2)
    assert watermark.main(args) == (0 if delivered else 5)
    out, err = capsys.readouterr()
    assert json.loads(out)["paged"] is False
    assert "PAGE-GROWTH pool-a" in err
    assert bool([p for p in channel.posts if "floor" in p]) is delivered
    assert ("ALARM-UNDELIVERED pool-a: floor:" in err) is not delivered


@pytest.mark.parametrize(("ledger", "code"), [(True, 0), (False, 5)])
def test_an_inode_page_is_told_by_its_ledger_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ledger: bool,
    code: int,
) -> None:
    overlay = disk.load_overlay(_run_args(tmp_path)[-1])
    monkeypatch.setattr(disk, "read_snapshot_overlay", lambda *_: overlay)
    probe = handler(tmp_path, InMemoryHostDiskPublisher())
    probe.inodes = lambda _path: disk.InodeUsage(1_000_000, 10_000)
    probe.open_channel = lambda _timeout: _Channel()

    class Ledger:
        def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
            return ModelAppendOutcome(status="accepted", message=request_id)

    probe.inode_appender = Ledger() if ledger else None
    monkeypatch.setattr(watermark, "HandlerLabDiskWatermark", lambda **_: probe)
    assert watermark.main(["run", "--host", "pool-a"]) == code
    err = capsys.readouterr().err
    assert "PAGE-INODES pool-a" in err
    assert ("ALARM-UNDELIVERED pool-a: inode:" in err) is not ledger
