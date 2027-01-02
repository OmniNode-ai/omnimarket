# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decision map is a snapshot no node refreshes, so its page says how old the data is."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_factory_floor_publish_effect"
    / "page/reports/decision-map/index.html"
)

HARNESS = """
const src = require("fs").readFileSync(process.argv[1], "utf8");
const fn = src.match(/function snapshotNotice\\([^]*?\\n}/);
if (!fn) { console.error("no snapshotNotice function"); process.exit(1); }
const make = new Function("dayLong", "esc", fn[0] + "; return snapshotNotice;");
const notice = make(s => "DAY " + s, s => String(s));
process.stdout.write(notice({asof: process.argv[2], window: "W"}, Date.parse(process.argv[3])));
"""


def _notice(asof: str, now: str) -> str:
    node = shutil.which("node")
    assert node, "the decision map page test requires Node.js"
    run = subprocess.run(
        [node, "-e", HARNESS, str(PAGE), asof, now],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert run.returncode == 0, run.stderr
    return run.stdout


@pytest.mark.parametrize(
    ("now", "age"),
    [
        ("2027-01-02T09:00:00Z", "64 days old"),
        ("2026-11-01T00:00:00Z", "2 days old"),
        ("2026-10-31T23:59:00Z", "1 day old"),
        ("2026-10-30T12:00:00Z", "less than a day old"),
    ],
)
def test_decision_map_age_is_stated(now: str, age: str) -> None:
    text = _notice("2026-10-30T00:00:00Z", now)
    assert f"This data is <b>{age}</b>." in text
    assert "DAY 2026-10-30T00:00:00Z" in text
    assert "No node refreshes this data yet" in text


def test_decision_map_age_of_an_unreadable_date_is_unknown() -> None:
    text = _notice("not-a-date", "2027-01-02T09:00:00Z")
    assert "The age of this data is <b>unknown</b>." in text
    assert "NaN" not in text


def test_decision_map_page_draws_the_notice_from_the_function() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert ".innerHTML=snapshotNotice(D,Date.now());" in page.replace(" = ", "=")
