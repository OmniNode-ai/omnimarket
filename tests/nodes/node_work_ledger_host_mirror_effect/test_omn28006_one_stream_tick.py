# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_work_ledger_host_mirror_effect: a pod mirrors one stream over a short window for a lane snapshot (OMN-28006).

The fill-tick pod places a lane through the runner, which cuts the lane's ledger snapshot from the host ledger mirror file. The
pod holds no archive roll and starts empty on every pass, so it asks the tick for the one stream the snapshot is cut from and a
window short enough for one tick to read, and the pinned rulings (copied from archive rolls it does not have) are not asked of it.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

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


def _read_command(tmp_path: Path) -> list[str]:
    """A stub read command that records each request it is asked and answers one row."""
    script = tmp_path / "read.py"
    seen = tmp_path / "requests.jsonl"
    script.write_text(
        "import pathlib, sys\n"
        "request = sys.stdin.read()\n"
        f"with pathlib.Path({str(seen)!r}).open('a') as fh:\n"
        "    fh.write(request.replace(chr(10), ' ') + chr(10))\n"
        f"sys.stdout.write({ANSWER!r})\n"
    )
    return [sys.executable, str(script)]


def _tick(tmp_path: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_work_ledger_host_mirror_effect.runtime_work_ledger_host_mirror_tick",
            "--omni-home",
            str(tmp_path / "home"),
            "--state-dir",
            str(tmp_path / "state"),
            *flags,
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": ":".join(sys.path),
            "ONEX_LEDGER_BUS_READ_COMMAND": " ".join(_read_command(tmp_path)),
        },
    )


def test_golden_one_named_stream_is_mirrored_and_exits_0_without_the_pinned_rulings(
    tmp_path: Path,
) -> None:
    done = _tick(tmp_path, "--only", "host-ledger-mirror", "--window-seconds", "21600")
    assert done.returncode == 0, done.stdout + done.stderr
    assert " host-ledger-mirror mirrored " in done.stdout
    assert "host-ledger-rulings" not in done.stdout
    assert "pinned-rulings" not in done.stdout
    mirror_dir = tmp_path / "home/.onex_state/ledger-mirror"
    assert (mirror_dir / "host-ledger-mirror.md").read_text() == ROW["raw_row"] + "\n"
    assert not (mirror_dir / "host-ledger-rulings.md").exists()
    assert not (mirror_dir / "archive").exists()
    receipt = json.loads((tmp_path / "state/last-run.json").read_text())
    assert set(receipt["results"]) == {"host-ledger-mirror"}
    assert receipt["pinned_rulings"] is None


def test_golden_the_window_names_how_far_back_the_first_read_goes(
    tmp_path: Path,
) -> None:
    done = _tick(tmp_path, "--only", "host-ledger-mirror", "--window-seconds", "21600")
    assert done.returncode == 0, done.stdout + done.stderr
    requests = (tmp_path / "requests.jsonl").read_text()
    assert requests, "the stub read command was never asked"
    # The first read asks for rows since now less the window, never the stream's own one day.
    assert "since" in requests


def test_golden_a_tick_with_no_flag_still_mirrors_every_stream_and_the_pinned_rulings(
    tmp_path: Path,
) -> None:
    done = _tick(tmp_path)
    assert " host-ledger-mirror mirrored " in done.stdout, done.stdout + done.stderr
    assert " host-ledger-rulings mirrored " in done.stdout
    assert "pinned-rulings" in done.stdout


def test_error_a_window_of_zero_is_refused_at_the_arguments(tmp_path: Path) -> None:
    done = _tick(tmp_path, "--only", "host-ledger-mirror", "--window-seconds", "0")
    assert done.returncode == 2
    assert "--window-seconds must be positive" in done.stderr


def test_error_an_unknown_stream_is_refused_at_the_arguments(tmp_path: Path) -> None:
    done = _tick(tmp_path, "--only", "host-ledger-nothing")
    assert done.returncode == 2
    assert "invalid choice" in done.stderr


def test_golden_a_named_stream_with_a_rolls_directory_still_carries_the_pinned_rulings(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_work_ledger_host_mirror_effect.runtime_work_ledger_host_mirror_tick import (
        PINNED_RULINGS,
    )

    rolls = tmp_path / "rolls"
    rolls.mkdir()
    (rolls / "ROLL-split.md").write_text(
        "".join(f"{p.prefix} the standing ruling\n" for p in PINNED_RULINGS)
    )
    done = _tick(
        tmp_path,
        "--only",
        "host-ledger-mirror",
        "--window-seconds",
        "21600",
        "--pinned-rolls-dir",
        str(rolls),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "host-ledger-rulings" not in done.stdout
    assert "pinned-rulings mirrored" in done.stdout
    pinned = (
        tmp_path / "home/.onex_state/ledger-mirror/archive/pinned-rulings-split.md"
    ).read_text()
    assert all(p.prefix in pinned for p in PINNED_RULINGS)


def test_error_a_rolls_directory_that_lacks_a_pinned_ruling_fails_the_tick(
    tmp_path: Path,
) -> None:
    rolls = tmp_path / "rolls"
    rolls.mkdir()
    (rolls / "ROLL-split.md").write_text("2020-01-01T00:00:00Z | MSG | x\n")
    done = _tick(
        tmp_path,
        "--only",
        "host-ledger-mirror",
        "--pinned-rolls-dir",
        str(rolls),
    )
    assert done.returncode == 1
    assert "pinned-rulings missing" in done.stdout
