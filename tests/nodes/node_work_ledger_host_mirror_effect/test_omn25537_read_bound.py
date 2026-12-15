# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_work_ledger_host_mirror_effect: the read bound is longer than a read on a saturated host (OMN-25537).

Measured 2026-12-14 about 23:55Z, one ``ledger query --stdin`` rows read took 22.5 to 63.2 s on a host at load 41 of 56
cores, 21.6 to 47.1 s at load 63 of 80 and 4.6 to 15.9 s at load 29 of 32. The mirror's bound was a fixed 25.0 s, so
32 of 39 runs since the host's last boot were refused. The bound now comes from a typed setting that defaults to 90 s.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers.adapter_bus_read import (
    BusLedgerRowsReader,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers.handler_work_ledger_host_mirror import (
    HandlerWorkLedgerHostMirror,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_work_ledger_host_mirror import (
    EnumHostMirrorStatus,
    ModelHostMirrorRequest,
)

pytestmark = pytest.mark.unit

SLOWEST_MEASURED_SECONDS = 63.2
ROW = {
    "row_id": "a",
    "row_ts": "2026-12-14T23:55:05Z",
    "raw_row": "2026-12-14T23:55:05Z | MSG | x",
}
ANSWER = json.dumps(
    {
        "status": "ok",
        "error": None,
        "refusal": None,
        "rows": [ROW],
        "next_cursor": None,
        "freshness": {"newest_row_ts": "2026-12-14T23:55:05Z"},
    }
)


def _slow_command(
    tmp_path: Path, sleep_seconds: float, *, first_call_only: bool
) -> list[str]:
    """A stub read command that sleeps, then answers one row."""
    script = tmp_path / "slow_read.py"
    marker = tmp_path / "called"
    script.write_text(
        "import json, pathlib, sys, time\n"
        "request = json.loads(sys.stdin.read())\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        f"slow = not ({first_call_only!r} and marker.exists())\n"
        "marker.write_text('1')\n"
        f"time.sleep({sleep_seconds!r}) if slow else None\n"
        f"sys.stdout.write({ANSWER!r})\n"
    )
    return [sys.executable, str(script)]


def _tick(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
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
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": ":".join(sys.path), **env},
    )


def test_golden_a_read_that_takes_30_s_is_mirrored_not_refused(tmp_path: Path) -> None:
    """At the merge base the 25.0 s bound refused this read with the 25 s timeout text."""
    command = _slow_command(tmp_path, 30, first_call_only=True)
    done = _tick(tmp_path, {"ONEX_LEDGER_BUS_READ_COMMAND": " ".join(command)})
    first = done.stdout.splitlines()[0]
    assert " host-ledger-mirror mirrored " in first, done.stdout + done.stderr
    assert "timed out" not in done.stdout
    mirror = tmp_path / "home/.onex_state/ledger-mirror/host-ledger-mirror.md"
    assert mirror.read_text() == ROW["raw_row"] + "\n"


def test_golden_the_default_bound_is_above_the_slowest_measured_read() -> None:
    from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_host_mirror_settings import (
        ModelHostMirrorSettings,
    )

    assert ModelHostMirrorSettings().read_timeout_seconds == 90.0
    assert ModelHostMirrorSettings().read_timeout_seconds > SLOWEST_MEASURED_SECONDS


def test_golden_the_unit_environment_sets_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_host_mirror_settings import (
        ModelHostMirrorSettings,
    )

    monkeypatch.setenv("ONEX_LEDGER_MIRROR_READ_TIMEOUT_SECONDS", "120")
    assert ModelHostMirrorSettings().read_timeout_seconds == 120.0


def test_error_a_read_over_the_bound_is_refused_and_names_the_seconds(
    tmp_path: Path,
) -> None:
    command = _slow_command(tmp_path, 3, first_call_only=False)
    result = HandlerWorkLedgerHostMirror(BusLedgerRowsReader(command, 1.0)).handle(
        ModelHostMirrorRequest(
            mirror_path=tmp_path / "m.md",
            state_path=tmp_path / "s.json",
            window_seconds=86400,
            now=datetime(2026, 12, 14, 23, 55, tzinfo=UTC),
        )
    )
    assert result.status is EnumHostMirrorStatus.REFUSED
    found = re.search(r"slowest read ([0-9.]+) s", result.detail)
    assert found, result.detail
    assert 0.9 <= float(found.group(1)) < 3


def test_golden_a_mirrored_run_names_the_seconds_of_its_slowest_read(
    tmp_path: Path,
) -> None:
    command = _slow_command(tmp_path, 1.5, first_call_only=False)
    result = HandlerWorkLedgerHostMirror(BusLedgerRowsReader(command, 20.0)).handle(
        ModelHostMirrorRequest(
            mirror_path=tmp_path / "m.md",
            state_path=tmp_path / "s.json",
            window_seconds=86400,
            now=datetime(2026, 12, 14, 23, 55, tzinfo=UTC),
        )
    )
    assert result.status is EnumHostMirrorStatus.MIRRORED
    found = re.search(r"slowest read ([0-9.]+) s", result.detail)
    assert found, result.detail
    assert float(found.group(1)) >= 1.5
