# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One unanswered ledger read never ends a fill pass in its prepare step (OMN-27381 AC3).

The lab fill pod's prepare step runs the host mirror tick on an empty state directory, under ``sh -e``. On 2026-12-22 at
about 02:20Z the ledger reader (one replica, replaced by stopping the old pod first) had no ready pod for longer than the
read command's 60 s bus bound. The tick asked once, ended ``refused ... slowest read 67.1 s`` with exit 1, and the whole
pass ended with it. The same pages answered in 2 to 3 s each half an hour later.
"""

from __future__ import annotations

import json
import shlex
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_host_mirror_effect.runtime_work_ledger_host_mirror_tick import (
    READ_COMMAND_ENV,
    main,
)

pytestmark = pytest.mark.unit

TIMEOUT_STDERR = "Error: Work-ledger read refused (TimeoutError)"
OTHER_STDERR = "Error: Work-ledger read refused (KafkaConnectionError)"
ROW = "2026-12-22T02:00:00Z | CLAIM | lane=x | ticket=OMN-1"


def _reader(tmp_path: Path, *, failures: int, stderr: str) -> tuple[str, Path]:
    """A read command that fails ``failures`` times with ``stderr``, then answers one row."""
    calls = tmp_path / "calls"
    answer = json.dumps(
        {
            "status": "ok",
            "rows": [
                {"row_id": "r1", "row_ts": "2026-12-22T02:00:00Z", "raw_row": ROW}
            ],
            "next_cursor": None,
            "freshness": {"newest_row_ts": "2026-12-22T02:00:00Z"},
        }
    )
    script = tmp_path / "read.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import pathlib, sys
            calls = pathlib.Path({str(calls)!r})
            n = len(calls.read_text()) if calls.exists() else 0
            calls.write_text("x" * (n + 1))
            if n < {failures}:
                sys.stderr.write({stderr!r} + "\\n")
                sys.exit(1)
            print({answer!r})
            """
        ),
        encoding="utf-8",
    )
    return shlex.join([sys.executable, str(script)]), calls


def _tick(tmp_path: Path) -> int:
    return main(
        [
            "--omni-home",
            str(tmp_path / "home"),
            "--state-dir",
            str(tmp_path / "state"),
            "--only",
            "host-ledger-mirror",
            "--window-seconds",
            "21600",
        ]
    )


def _mirror(tmp_path: Path) -> Path:
    return tmp_path / "home/.onex_state/ledger-mirror/host-ledger-mirror.md"


def test_fill_prepare_ledger_timeout_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    command, calls = _reader(tmp_path, failures=1, stderr=TIMEOUT_STDERR)
    monkeypatch.setenv(READ_COMMAND_ENV, command)

    assert _tick(tmp_path) == 0

    assert len(calls.read_text()) == 2
    assert _mirror(tmp_path).read_text(encoding="utf-8") == ROW + "\n"
    assert "asked again 1 time(s)" in capsys.readouterr().out


def test_fill_prepare_ledger_timeout_that_persists_ends_named_and_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    command, calls = _reader(tmp_path, failures=99, stderr=TIMEOUT_STDERR)
    monkeypatch.setenv(READ_COMMAND_ENV, command)

    assert _tick(tmp_path) == 1

    assert len(calls.read_text()) == 3
    out = capsys.readouterr().out
    assert "host-ledger-mirror refused" in out
    assert "rows page 1 since " in out
    assert "unanswered after 3 reads" in out
    assert "slowest read" in out


def test_fill_prepare_ledger_timeout_reread_is_not_given_to_other_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    command, calls = _reader(tmp_path, failures=99, stderr=OTHER_STDERR)
    monkeypatch.setenv(READ_COMMAND_ENV, command)

    assert _tick(tmp_path) == 1

    assert len(calls.read_text()) == 1


def test_fill_prepare_ledger_timeout_on_a_resumed_mirror_is_left_to_the_next_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host's timer tick holds a watermark and runs again in 120 s; its run limit leaves no room to ask twice."""
    command, _ = _reader(tmp_path, failures=0, stderr="")
    monkeypatch.setenv(READ_COMMAND_ENV, command)
    assert _tick(tmp_path) == 0
    state = tmp_path / "state/host-ledger-mirror-state.json"
    assert datetime.fromisoformat(
        json.loads(state.read_text(encoding="utf-8"))["watermark"]
    ) == datetime(2026, 12, 22, 2, tzinfo=UTC)

    command, calls = _reader(tmp_path, failures=99, stderr=TIMEOUT_STDERR)
    monkeypatch.setenv(READ_COMMAND_ENV, command)
    calls.unlink()

    assert _tick(tmp_path) == 1

    assert len(calls.read_text()) == 1
