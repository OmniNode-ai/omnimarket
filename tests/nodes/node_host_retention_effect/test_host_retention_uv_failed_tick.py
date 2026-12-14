# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The uv cache class that removed 0 bytes and still read ok (h105, last-run.json 2026-11-30T11:07Z, exit_code 3).

The recorded tick: OSError on ``~/.cache/uv``, ``archive-v0`` and ``git-v0/checkouts``, 900 s spent, class status ok, nothing alarmed.
Exemplar: ``test_host_retention_uv_free_disk.py`` (same node, same fakes). The three behaviours:

1. each OSError is recorded with its errno and path;
2. entries go oldest first, one at a time; an entry held or failing never aborts the class, and one unreadable tree or an
   exhausted time budget leaves the entries already read usable;
3. a tick with an error, or one that frees 0 bytes while the volume is under the placement bar (min_free_gib), reports
   ``failed`` and raises the alarm on the contract's declared failure topic.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_retention_effect import runtime_host_retention
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    FilesystemUvArchive,
    ScanIncompleteError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelUvArchiveEntry,
)
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    FakeDisk,
    FakeUvArchive,
    make_ports,
    overlay_file,
)

pytestmark = pytest.mark.unit

_GIB = 2**30
_DAY = 86400.0


def _entry(name: str, gib: int, days: float) -> ModelUvArchiveEntry:
    return ModelUvArchiveEntry(
        name=name, bytes=gib * _GIB, newest_mtime=NOW - days * _DAY, linked=False
    )


def _cache(path: Path, buckets: tuple[str, ...] = ("archive-v0",)) -> dict[str, object]:
    return {
        "path": str(path),
        "uv_binary": "uv",
        "timeout_seconds": 900,
        "free_disk": {
            "min_free_gib": 50.0,
            "target_free_gib": 60.0,
            "buckets": list(buckets),
            "keep_days": 7.0,
        },
    }


class _PerEntryArchive(FakeUvArchive):
    """Fails the remove of the named entries with a real errno and path; the others succeed."""

    def __init__(
        self,
        entries: list[ModelUvArchiveEntry] | dict[str, list[ModelUvArchiveEntry]],
        *,
        deny: dict[str, int],
    ) -> None:
        super().__init__(entries)
        self.deny = deny

    def remove(
        self, bucket_dir: str, name: str, marker_suffix: str | None = None
    ) -> None:
        if name in self.deny:
            code = self.deny[name]
            raise OSError(code, os.strerror(code), f"{bucket_dir}/{name}/file")
        super().remove(bucket_dir, name)


class _RaisingScan(FakeUvArchive):
    def __init__(self, failure: OSError) -> None:
        super().__init__({})
        self.failure = failure

    def scan(
        self,
        bucket_dir: str,
        depth: int,
        timeout_s: float,
        marker_suffix: str | None = None,
    ) -> list[ModelUvArchiveEntry]:
        raise self.failure


def _run(
    tmp_path: Path,
    archive: FakeUvArchive,
    *,
    free_gib: float = 3.0,
    dry_run: bool = False,
    buckets: tuple[str, ...] = ("archive-v0",),
):
    cache = tmp_path / "uv-cache"
    cache.mkdir(exist_ok=True)
    return HandlerHostRetention(
        now=lambda: NOW,
        references=lambda: ProcessReferences(),
        ports=make_ports(uv_archive=archive, disk=FakeDisk(free=int(free_gib * _GIB))),
    ).handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, uv_caches=[_cache(cache, buckets)]),
            dry_run=dry_run,
        )
    )


def test_recorded_tick_errors_carry_errno_and_path(tmp_path: Path) -> None:
    """(1) The h105 tick: the bucket scan fails; the class result names errno and path, not just the type."""
    denied = PermissionError(errno.EACCES, "Permission denied", "/cache/uv/archive-v0")
    result = _run(tmp_path, _RaisingScan(denied))

    [detail] = result.error_details
    assert (detail.class_name, detail.errno, detail.errno_name) == (
        "uv_cache",
        errno.EACCES,
        "EACCES",
    )
    assert detail.path == "/cache/uv/archive-v0"
    assert result.status == "failed"


def test_one_failing_entry_never_aborts_the_class(tmp_path: Path) -> None:
    """(2) Oldest first; the failing middle entry is recorded and the rest are still removed."""
    archive = _PerEntryArchive(
        [_entry("a", 20, 90), _entry("b", 20, 80), _entry("c", 20, 70)],
        deny={"b": errno.EACCES},
    )
    result = _run(tmp_path, archive, free_gib=3.0)

    assert archive.removed == ["archive-v0/a", "archive-v0/c"]
    assert [(d.errno_name, Path(d.path).parent.name) for d in result.error_details] == [
        ("EACCES", "b")
    ]
    assert result.totals[0].freed_bytes == 40 * _GIB
    assert result.status == "failed", (
        "a tick that hit an error is not ok even when it freed bytes"
    )


def test_one_unreadable_entry_does_not_hide_the_readable_ones(tmp_path: Path) -> None:
    """(2) A scan that met an unreadable tree or its time budget hands over the entries read so far."""
    partial = ScanIncompleteError(
        errno.ETIMEDOUT,
        "scan past the deadline",
        "/cache/uv/git-v0/checkouts",
        entries=[_entry("old", 20, 90)],
    )

    class _Partial(_RaisingScan):
        pass

    archive = _Partial(partial)
    archive.removed = []

    class _Removing(_Partial):
        def remove(
            self, bucket_dir: str, name: str, marker_suffix: str | None = None
        ) -> None:
            self.removed.append(name)

    removing = _Removing(partial)
    result = _run(tmp_path, removing)

    assert removing.removed == ["old"]
    assert result.error_details[0].errno_name == "ETIMEDOUT"
    assert result.status == "failed"


def test_zero_bytes_freed_under_the_placement_bar_is_failed(tmp_path: Path) -> None:
    """(3) Nothing errored, nothing was old enough, the volume is at 3 of the 50 GiB bar: failed, not ok."""
    archive = FakeUvArchive([_entry("fresh", 20, 1)])
    result = _run(tmp_path, archive, free_gib=3.0)

    assert result.errors == ()
    assert result.totals[0].freed_bytes == 0
    assert result.status == "failed"


def test_enough_free_disk_and_a_dry_run_stay_ok(tmp_path: Path) -> None:
    """Positive controls: over the bar, or a report-only run, is not a failure."""
    assert _run(tmp_path, FakeUvArchive([]), free_gib=80.0).status == "ok"
    assert (
        _run(
            tmp_path, FakeUvArchive([_entry("a", 20, 90)]), free_gib=3.0, dry_run=True
        ).status
        == "ok"
    )


class _Alarm:
    def __init__(self, delivered: bool = True) -> None:
        self.sent: list[dict[str, object]] = []
        self.delivered = delivered

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: object,
        event_id: str,
        **_: object,
    ) -> bool:
        self.sent.append({"topic": topic, "payload": payload})
        return self.delivered


def _cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    archive: FakeUvArchive,
    alarm: _Alarm,
) -> int:
    cache = tmp_path / "uv-cache"
    cache.mkdir(exist_ok=True)
    monkeypatch.setattr(
        runtime_host_retention,
        "HandlerHostRetention",
        lambda: HandlerHostRetention(
            now=lambda: NOW,
            references=lambda: ProcessReferences(),
            ports=make_ports(uv_archive=archive, disk=FakeDisk(free=3 * _GIB)),
        ),
    )
    overlay = overlay_file(tmp_path, uv_caches=[_cache(cache)])
    return runtime_host_retention.main(
        ["run", "--host", "pool-a", "--overlay-file", overlay], publisher=alarm
    )


def test_failed_tick_raises_the_declared_alarm_and_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = yaml.safe_load(
        (Path(runtime_host_retention.__file__).parent / "contract.yaml").read_text()
    )
    declared = contract["runtime_dispatch"]["terminal_events"]["failure"]
    alarm = _Alarm()

    code = _cli(
        tmp_path,
        monkeypatch,
        _RaisingScan(PermissionError(13, "Permission denied", "/x")),
        alarm,
    )

    assert code == runtime_host_retention.EXIT_INDETERMINATE
    assert [s["topic"] for s in alarm.sent] == [declared]
    assert json.loads(capsys.readouterr().out)["status"] == "failed"


def test_an_alarm_the_bus_refused_is_said_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _cli(
        tmp_path,
        monkeypatch,
        _RaisingScan(OSError(5, "io", "/x")),
        _Alarm(delivered=False),
    )

    assert code == runtime_host_retention.EXIT_INDETERMINATE
    assert "ALARM-UNDELIVERED" in capsys.readouterr().err


def test_a_clean_tick_raises_no_alarm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alarm = _Alarm()
    cache = tmp_path / "uv-cache"
    cache.mkdir()
    monkeypatch.setattr(
        runtime_host_retention,
        "HandlerHostRetention",
        lambda: HandlerHostRetention(
            now=lambda: NOW,
            references=lambda: ProcessReferences(),
            ports=make_ports(
                uv_archive=FakeUvArchive([]), disk=FakeDisk(free=80 * _GIB)
            ),
        ),
    )
    overlay = overlay_file(tmp_path, uv_caches=[_cache(cache)])
    assert (
        runtime_host_retention.main(
            ["run", "--host", "pool-a", "--overlay-file", overlay], publisher=alarm
        )
        == 0
    )
    assert alarm.sent == []


def test_filesystem_port_removes_a_read_only_tree_and_keeps_the_rest_of_a_scan(
    tmp_path: Path,
) -> None:
    """The real port: a read-only entry (uv unpacks wheels read-only) is removed; an unreadable entry is reported, not fatal."""
    bucket = tmp_path / "archive-v0"
    ro = bucket / "ro"
    (ro / "sub").mkdir(parents=True)
    (ro / "sub" / "f.py").write_text("x")
    (ro / "sub").chmod(0o555)
    ro.chmod(0o555)
    FilesystemUvArchive().remove(str(bucket), "ro")
    assert not ro.exists()

    (bucket / "good").mkdir()
    (bucket / "good" / "f").write_text("x")
    bad = bucket / "bad"
    (bad / "inner").mkdir(parents=True)
    bad.chmod(0)
    try:
        if os.geteuid() == 0:
            pytest.skip("root reads a mode 0 folder; the control needs a non-root user")
        with pytest.raises(ScanIncompleteError) as caught:
            FilesystemUvArchive().scan(str(bucket), 1, 60.0)
        assert [e.name for e in caught.value.entries] == ["good"]
        assert caught.value.errno == errno.EACCES
        assert caught.value.filename == str(bad)
    finally:
        bad.chmod(0o755)
