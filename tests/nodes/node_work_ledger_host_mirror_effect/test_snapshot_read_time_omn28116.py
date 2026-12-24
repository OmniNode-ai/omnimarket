# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill pass's ledger snapshot read stays inside the time it is given (OMN-28116 AC23).

The fill pod's prepare step runs one tick on an empty state directory over a 6 hour window. Each read is a process
start and a bus session, so the time goes with the number of reads and the bytes of their answers. The read command
here is a stand-in for ``onex ledger query --stdin`` that answers the measured shape and refuses an answer over the
read node's byte bound; the time is counted from what it was asked and answered, never from this host's clock.
"""

from __future__ import annotations

import json
import shlex
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_host_mirror_effect import (
    runtime_work_ledger_host_mirror_tick as tick,
)

# Read on a lab host on 2026-12-24: 1223 rows of the authority kinds in a 6 hour window, 200 rows a page, 7 reads of
# about 2.2 s each, about 2.9 MB answered in all.
ROWS = 1223
ROW_BYTES = 670
BOUND_BYTES = 917516
SECONDS_PER_READ = 2.0
SECONDS_PER_MEGABYTE = 0.5
# The time given to the snapshot read in this test: three reads of the measured shape.
SNAPSHOT_READ_SECONDS = 8.0

# One stamp for the module: two ticks of a test must be answered the same rows.
START = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

FAKE_READ = r"""
import json, sys
from datetime import datetime, timedelta

rows_count, row_bytes, bound, log, start, stamped = sys.argv[1:7]
request = json.load(sys.stdin)
first = datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ")
lines = []
for index in range(int(rows_count)):
    at = (first + timedelta(seconds=index)).strftime("%Y-%m-%dT%H:%M:%SZ")
    head = f"{at} | CLAIM | lane=l{index} | "
    if stamped == "no" and index == 5:
        head = f"- {head}"
    lines.append(head + "x" * (int(row_bytes) - len(head)))
lines = [line for line in lines if line.removeprefix("- ")[:20] >= request["since"]]
offset = int(request.get("cursor") or 0)
page = lines[offset : offset + request["page_size"]]
typed = [] if request.get("lines_only") else [
    {"row_id": line.split("lane=")[1].split(" ")[0], "row_ts": line.removeprefix("- ")[:20], "text": line, "raw_row": line}
    for line in page
]
end = offset + len(page)
text = json.dumps({
    "status": "ok", "rows": typed, "lines": page,
    "next_cursor": str(end) if end < len(lines) else None,
    "freshness": {"newest_row_ts": lines[-1].removeprefix("- ")[:20]},
})
refused = len(text) > int(bound)
with open(log, "a") as held:
    held.write(json.dumps({"bytes": 0 if refused else len(text), "request": request}) + "\n")
if refused:
    sys.stderr.write(f"Error: the rows answer would be {len(text)} bytes against the bound of {bound} bytes\n")
    sys.exit(1)
sys.stdout.write(text)
"""


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    row_bytes: int = ROW_BYTES,
    stamped: str = "yes",
) -> tuple[int, list[str], list[dict[str, object]]]:
    script = tmp_path / "fake_read.py"
    script.write_text(FAKE_READ, encoding="utf-8")
    log = tmp_path / "reads.jsonl"
    log.unlink(missing_ok=True)
    command = [
        sys.executable,
        str(script),
        str(ROWS),
        str(row_bytes),
        str(BOUND_BYTES),
        str(log),
        START,
        stamped,
    ]
    monkeypatch.setenv(tick.READ_COMMAND_ENV, shlex.join(command))
    code = tick.main(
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
    mirror = tmp_path / "home" / tick.MIRROR_DIRECTORY / "host-ledger-mirror.md"
    reads = [json.loads(line) for line in log.read_text().splitlines()]
    return code, mirror.read_text(encoding="utf-8").splitlines(), reads


def test_snapshot_read_takes_under_its_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, mirrored, reads = _run(tmp_path, monkeypatch)

    assert code == 0
    assert len(mirrored) == ROWS
    assert len({line.split(" | ")[2] for line in mirrored}) == ROWS
    taken = sum(
        SECONDS_PER_READ + int(str(read["bytes"])) / 1e6 * SECONDS_PER_MEGABYTE
        for read in reads
    )
    assert taken < SNAPSHOT_READ_SECONDS, f"{len(reads)} reads took {taken:.1f} s"


def test_a_resumed_tick_holds_the_rows_the_snapshot_took_as_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(tmp_path, monkeypatch)
    code, mirrored, reads = _run(tmp_path, monkeypatch)

    assert code == 0
    assert len(mirrored) == len(set(mirrored))
    assert not any("lines_only" in read["request"] for read in reads)  # type: ignore[operator]


@pytest.mark.parametrize(("row_bytes", "stamped"), [(1100, "yes"), (ROW_BYTES, "no")])
def test_lines_that_cannot_serve_are_read_as_typed_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row_bytes: int, stamped: str
) -> None:
    # 1000 lines of 1100 bytes are over the byte bound while 200 typed rows of them are under it; or a line with no stamp.
    code, mirrored, reads = _run(
        tmp_path, monkeypatch, row_bytes=row_bytes, stamped=stamped
    )

    assert code == 0
    assert len(mirrored) == ROWS
    assert reads[0]["request"]["lines_only"] is True  # type: ignore[index]
    assert "lines_only" not in reads[1]["request"]  # type: ignore[operator]
