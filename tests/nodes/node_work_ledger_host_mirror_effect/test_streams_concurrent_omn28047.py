# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host mirror's two stream reads run at the same time, so the unit limit is one read bound and a start allowance (OMN-28047).

Measured 2026-12-14 to 2026-12-21 on the four lab hosts: the unit's 100 s limit ended 1,765 runs, because the tick read its two
streams one after the other, each read bounded at 90 s, while a single read measured p99 about 60 s and at most 71.9 s. A limit that
covers two serial bounds (190 s) puts the delivery bound out of reach (120 + 190 + 60 = 370 against 300), so the reads overlap and
the limit stays one bound plus the start.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_host_mirror_settings import (
    ModelHostMirrorSettings,
)

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_work_ledger_host_mirror_effect"
)
UNITS_CONTRACT = (
    NODE_DIR.parent / "node_host_installer_registry_units" / "contract.yaml"
)
UNIT = "ledger-host-mirror-systemd"
# One read overlaps the other when each holds its read for this long: serial reads would take twice as long.
HOLD_SECONDS = 1.5


def _recording_read_command(tmp_path: Path) -> list[str]:
    """A read command that notes when it began and ended, and holds the read for HOLD_SECONDS."""
    script = tmp_path / "read.py"
    script.write_text(
        "import json, sys, time, os\n"
        "request = json.loads(sys.stdin.read())\n"
        "began = time.time()\n"
        f"time.sleep({HOLD_SECONDS})\n"
        f"with open({str(tmp_path / 'reads.jsonl')!r}, 'a') as f:\n"
        "    f.write(json.dumps({'began': began, 'ended': time.time()}) + '\\n')\n"
        "sys.stdout.write(json.dumps({'status': 'ok', 'error': None, 'refusal': None, 'rows': [],"
        " 'next_cursor': None, 'freshness': {'newest_row_ts': '2026-11-18T01:00:05Z'}}))\n"
    )
    return [sys.executable, str(script)]


def test_the_tick_reads_its_streams_at_the_same_time(tmp_path: Path) -> None:
    command = _recording_read_command(tmp_path)
    rolls = tmp_path / "home/docs/tracking/archive"
    rolls.mkdir(parents=True)
    (rolls / "x-split.md").write_text(
        "2026-09-29T06:34:17Z | RULING | lane=orchestrator-83 | the landing ruling\n"
    )
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_work_ledger_host_mirror_effect.runtime_work_ledger_host_mirror_tick",
            "--omni-home",
            str(tmp_path / "home"),
            "--state-dir",
            str(tmp_path / "state"),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": ":".join(sys.path),
            "ONEX_LEDGER_BUS_READ_COMMAND": " ".join(command),
        },
    )
    assert done.returncode == 0, done.stderr
    reads = [
        json.loads(line) for line in (tmp_path / "reads.jsonl").read_text().splitlines()
    ]
    assert len(reads) == 2
    first, second = sorted(reads, key=lambda r: r["began"])
    assert second["began"] < first["ended"], (
        "the second stream began after the first ended: the reads ran one after the other"
    )


def test_the_unit_limit_is_one_read_bound_and_the_start_allowance() -> None:
    delivery = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())["delivery"]
    unit = yaml.safe_load(UNITS_CONTRACT.read_text())["units"][UNIT]
    read_bound = ModelHostMirrorSettings().read_timeout_seconds
    assert unit["schedule"]["run_timeout_s"] == delivery["tick_run_seconds"]
    assert (
        unit["schedule"]["run_timeout_s"]
        >= read_bound + delivery["tick_start_allowance_seconds"]
    ), "the unit limit is under the read bound it wraps and the start allowance"


def test_the_delivery_bound_holds_with_the_start_allowance_in_the_run_limit() -> None:
    """Tick period, the run limit (one read bound and the start allowance) and the projection lag stay under max_seconds."""
    delivery = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())["delivery"]
    unit = yaml.safe_load(UNITS_CONTRACT.read_text())["units"][UNIT]
    allowance = delivery["tick_start_allowance_seconds"]
    read_bound = ModelHostMirrorSettings().read_timeout_seconds
    assert unit["schedule"]["run_timeout_s"] == read_bound + allowance
    assert (
        unit["schedule"]["start_interval"]
        + unit["schedule"]["run_timeout_s"]
        + delivery["projection_lag_seconds"]
        <= delivery["max_seconds"]
    )
