# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_lane_dispatch_intake_effect: the tick reads its MSG rows inside the ledger node's answer bound (OMN-26578).

Measured 2026-12-25 on one lab host, 230 of the newest 300 refusals of the dispatcher unit were the rows answer over
the bound of 917516 bytes: the tick asked 200 typed rows a page, each carrying its text twice. The stub command below
refuses an answer over that bound, as the node does.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_lane_dispatch_intake_effect.runtime_lane_dispatch_tick import (
    PAGE_SIZE,
    _dispatch_rows,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.protocols import (
    LedgerReadError,
)

pytestmark = pytest.mark.unit

TOTAL_ROWS = 300
BOUND_BYTES = 917516
ROW_TEMPLATE = "2026-12-14T23:55:05Z | MSG | to=labdispatch | id=m{i} | "


def _make_row(i: int, pad_to: int) -> str:
    """Build one row of exactly *pad_to* bytes."""
    base = ROW_TEMPLATE.format(i=i)
    if len(base) >= pad_to:
        return base
    return base + " " * (pad_to - len(base))


def _stub_command(tmp_path: Path, row_bytes: int) -> list[str]:
    """Return a command list that runs a stub ledger-read script."""
    script = tmp_path / "stub_ledger_read.py"
    script.write_text(
        "import json, sys\n"
        "\n"
        f"TOTAL = {TOTAL_ROWS}\n"
        f"BOUND = {BOUND_BYTES}\n"
        f"PAGE_SIZE_DEFAULT = {PAGE_SIZE}\n"
        f"ROW_TEMPLATE = {ROW_TEMPLATE!r}\n"
        f"ROW_BYTES = {row_bytes}\n"
        "\n"
        "def make_row(i):\n"
        "    base = ROW_TEMPLATE.format(i=i)\n"
        "    if len(base) >= ROW_BYTES:\n"
        "        return base\n"
        "    return base + ' ' * (ROW_BYTES - len(base))\n"
        "\n"
        "request = json.loads(sys.stdin.read())\n"
        "cursor = int(request.get('cursor', 0))\n"
        "page_size = request.get('page_size', PAGE_SIZE_DEFAULT)\n"
        "lines_only = request.get('lines_only', False)\n"
        "\n"
        "end = min(cursor + page_size, TOTAL)\n"
        "rows = []\n"
        "lines = []\n"
        "for i in range(cursor, end):\n"
        "    text = make_row(i)\n"
        "    rows.append({'row_id': str(i), 'row_ts': '2026-12-14T23:55:05Z', 'raw_row': text})\n"
        "    lines.append(text)\n"
        "\n"
        "next_cursor = str(end) if end < TOTAL else None\n"
        "\n"
        "if lines_only:\n"
        "    answer = {'status': 'ok', 'rows': [], 'lines': lines, 'next_cursor': next_cursor, 'freshness': {}}\n"
        "else:\n"
        "    answer = {'status': 'ok', 'rows': rows, 'lines': lines, 'next_cursor': next_cursor, 'freshness': {}}\n"
        "\n"
        "payload = json.dumps(answer)\n"
        "if len(payload.encode()) > BOUND:\n"
        "    sys.stderr.write(\n"
        "        f'Ledger node refused the request: the rows answer would be {len(payload.encode())} bytes '\n"
        "        f'against the bound of {BOUND} bytes, so it was not sent; set limit={page_size}'\n"
        "    )\n"
        "    sys.exit(1)\n"
        "\n"
        "sys.stdout.write(payload)\n"
    )
    return [sys.executable, str(script)]


@pytest.mark.parametrize("row_bytes", [3000, 6000])
def test_dispatch_intake_bounded_read_returns_every_row_in_order(
    tmp_path: Path, row_bytes: int
) -> None:
    """At 3000 bytes the lines alone fit a page of 200; at 6000 bytes the page has to shrink too."""
    rows = _dispatch_rows(_stub_command(tmp_path, row_bytes=row_bytes))

    assert [row.split(" | ")[3].strip() for row in rows] == [
        f"id=m{i}" for i in range(TOTAL_ROWS)
    ]


def test_dispatch_intake_bounded_read_single_row_over_bound_raises(
    tmp_path: Path,
) -> None:
    """A single row over the bound raises LedgerReadError."""
    # Each row is larger than the 917516-byte bound, so even one row in a page
    # will cause the stub to refuse.
    oversized = BOUND_BYTES + 1
    command = _stub_command(tmp_path, row_bytes=oversized)

    with pytest.raises(LedgerReadError):
        _dispatch_rows(command)
