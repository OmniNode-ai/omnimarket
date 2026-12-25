# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pod beside a host's mirror timer copies its window from that mirror instead of the bus (OMN-19998).

The lab fill pod starts empty on every pass, and its prepare step read six hours of the record from the bus each time:
36 to 188 s of a 590 s pass on 2026-12-24, one pass ending on that read. The machine it runs on keeps the same rows in
its own mirror, which a timer appends every 120 s.
"""

from __future__ import annotations

import json
import shlex
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_host_mirror_effect.runtime_work_ledger_host_mirror_tick import (
    READ_COMMAND_ENV,
    main,
)

pytestmark = pytest.mark.unit

SEED_ENV = "ONEX_LEDGER_MIRROR_SEED_FROM"
STREAM = "host-ledger-mirror"


def _stamp(seconds_ago: int) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _row(seconds_ago: int, lane: str) -> str:
    return f"{_stamp(seconds_ago)} | CLAIM | lane={lane} | ticket=OMN-1\n"


def _bus_reader(tmp_path: Path) -> tuple[str, Path]:
    """A read command that records that it ran and answers one row."""
    calls = tmp_path / "calls"
    stamp = _stamp(5)
    answer = json.dumps(
        {
            "status": "ok",
            "rows": [
                {"row_id": "bus", "row_ts": stamp, "raw_row": f"{stamp} | MSG | bus"}
            ],
            "next_cursor": None,
            "freshness": {"newest_row_ts": stamp},
        }
    )
    script = tmp_path / "read.py"
    script.write_text(
        "import pathlib\n"
        f"pathlib.Path({str(calls)!r}).write_text('asked')\n"
        f"print({answer!r})\n",
        encoding="utf-8",
    )
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}", calls


def _tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: Path
) -> tuple[int, str, Path]:
    command, calls = _bus_reader(tmp_path)
    monkeypatch.setenv(READ_COMMAND_ENV, command)
    monkeypatch.setenv(SEED_ENV, str(seed))
    code = main(
        [
            "--omni-home",
            str(tmp_path / "home"),
            "--state-dir",
            str(tmp_path / "state"),
            "--only",
            STREAM,
            "--window-seconds",
            "3600",
        ]
    )
    mirror = tmp_path / "home" / ".onex_state" / "ledger-mirror" / f"{STREAM}.md"
    return code, mirror.read_text(encoding="utf-8"), calls


def test_golden_the_window_is_copied_from_the_host_mirror_without_a_bus_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old = _row(7200, "outside-the-window")
    first = _row(1800, "first")
    continued = "  a second line of the first row\n"
    last = _row(20, "last")
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / f"{STREAM}.md").write_text(
        old + "  a line of the old row\n" + first + continued + last + _stamp(1)[:12],
        encoding="utf-8",
    )

    code, mirrored, calls = _tick(tmp_path, monkeypatch, seed)

    assert code == 0
    assert mirrored == first + continued + last
    assert not calls.exists()
    assert "rows_appended=2" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        pytest.param(_row(900, "stopped-timer"), "over the bound of 300 s", id="stale"),
        pytest.param("", "newest row never", id="empty"),
        pytest.param(None, "no mirror to copy", id="absent"),
    ],
)
def test_a_host_mirror_that_cannot_serve_is_read_from_the_bus(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    content: str | None,
    reason: str,
) -> None:
    seed = tmp_path / "seed"
    seed.mkdir()
    if content is not None:
        (seed / f"{STREAM}.md").write_text(content, encoding="utf-8")

    code, mirrored, calls = _tick(tmp_path, monkeypatch, seed)

    assert code == 0
    assert calls.exists()
    assert mirrored.endswith(" | MSG | bus\n")
    assert "stopped-timer" not in mirrored
    assert reason in capsys.readouterr().out
