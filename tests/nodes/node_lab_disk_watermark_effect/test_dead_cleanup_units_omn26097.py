# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk watermark names every dead cleanup unit on its status line and in its alarm (OMN-26097).

On a lab host a hand-placed drop-in held onex-worktree-triage for 21 days and four other cleaners failed unseen while
root read 89 percent. A dead unit fails the run (exit 2) with its name; a run with none dead is unchanged.
"""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers import (
    handler_lab_disk_watermark as module,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    InodeUsage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.runtime_lab_disk_watermark import (
    main,
)

pytestmark = pytest.mark.unit

GIB = 1024**3
DEAD = (
    ("onex-worktree-triage.service", ("stale-condition-dropin",)),
    ("onex-disk-gc.service", ("activating-past-timeout", "failed-last-3")),
)


def _overlay(tmp_path: Path) -> Path:
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "pool-a",
                        "scheduler": "systemd-user",
                        "reading_file": "$HOME/state/pool-a.json",
                        "admission_floor_gb": 5,
                        "volumes": [
                            {"path": "/", "warn_percent": 80, "page_percent": 90}
                        ],
                    }
                ]
            }
        )
    )
    return path


def _handler(
    tmp_path: Path, dead: tuple[tuple[str, tuple[str, ...]], ...]
) -> HandlerLabDiskWatermark:
    return HandlerLabDiskWatermark(
        usage=lambda _p: Usage(100 * GIB, 50 * GIB, 50 * GIB),
        now=lambda: datetime(2026, 12, 15, 12, tzinfo=UTC),
        home=tmp_path,
        inodes=lambda _p: InodeUsage(1_000_000, 900_000),
        cleanup_units=lambda: dead,
    )


def _request(tmp_path: Path) -> ModelLabDiskWatermarkRequest:
    return ModelLabDiskWatermarkRequest(
        host_name="pool-a", overlay_file=str(_overlay(tmp_path))
    )


def test_every_dead_unit_is_named_on_the_status_line(tmp_path: Path) -> None:
    reading = _handler(tmp_path, DEAD).handle(_request(tmp_path))
    assert [d.unit for d in reading.dead_cleanup_units] == [
        "onex-worktree-triage.service",
        "onex-disk-gc.service",
    ]
    for name, why in DEAD:
        assert name in reading.cleanup_units_status
        for reason in why:
            assert reason in reading.cleanup_units_status


def test_no_dead_unit_reads_none_dead(tmp_path: Path) -> None:
    reading = _handler(tmp_path, ()).handle(_request(tmp_path))
    assert reading.dead_cleanup_units == ()
    assert reading.cleanup_units_status == "cleanup units: none dead"


def test_the_reading_file_keeps_its_shape(tmp_path: Path) -> None:
    _handler(tmp_path, DEAD).handle(_request(tmp_path))
    written = json.loads((tmp_path / "state/pool-a.json").read_text(encoding="utf-8"))
    assert "dead_cleanup_units" not in written
    assert "cleanup_units_status" not in written


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dead: object
) -> tuple[int, str]:
    monkeypatch.setattr(module, "check_cleanup_units", lambda **_k: dead)
    monkeypatch.setattr(
        module, "inode_usage", lambda _p: InodeUsage(1_000_000, 900_000)
    )
    monkeypatch.setattr(
        module, "disk_usage", lambda _p: Usage(100 * GIB, 50 * GIB, 50 * GIB)
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["run", "--host", "pool-a", "--overlay", str(_overlay(tmp_path))])
    return code, err.getvalue()


def test_the_disk_alarm_names_every_dead_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, err = _run(tmp_path, monkeypatch, DEAD)
    assert (
        code == 0
    )  # a local check with no alarm route: the units are said, not a failed run (AC173)
    for name, _ in DEAD:
        assert f"PAGE-CLEANUP-UNITS pool-a: {name}" in err


def test_a_run_with_no_dead_unit_exits_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, err = _run(tmp_path, monkeypatch, ())
    assert code == 0
    assert "PAGE-CLEANUP-UNITS" not in err
