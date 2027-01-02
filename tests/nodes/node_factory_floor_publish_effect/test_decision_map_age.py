# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The decision map is a snapshot no node refreshes, so its page says how old the data is."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_factory_floor_publish_effect"
    / "page/reports/decision-map/index.html"
)

REPORTS_INDEX = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_factory_floor_publish_effect"
    / "page/reports/index.html"
)

HARNESS = """
const src = require("fs").readFileSync(process.argv[1], "utf8");
const fnAge = src.match(/function ageText\\([^]*?\\n}/);
if (!fnAge) { console.error("no ageText function"); process.exit(1); }
const fnNotice = src.match(/function snapshotNotice\\([^]*?\\n}/);
if (!fnNotice) { console.error("no snapshotNotice function"); process.exit(1); }
const make = new Function("dayLong", "esc", fnAge[0] + "\\n" + fnNotice[0] + "; return snapshotNotice;");
const notice = make(s => "DAY " + s, s => String(s));
process.stdout.write(notice(process.argv[2], "W", Date.parse(process.argv[3])));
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
        ("2027-01-02T13:00:00Z", "65 days old"),
        ("2026-11-01T00:00:00Z", "2 days old"),
        ("2026-10-31T23:59:00Z", "48 hours old"),
        ("2026-10-30T12:00:00Z", "12 hours old"),
    ],
)
def test_decision_map_age_is_stated(now: str, age: str) -> None:
    text = _notice("2026-10-30T00:00:00Z", now)
    assert f"Age of this data: <b>{age}</b>." in text
    assert "DAY 2026-10-30T00:00:00Z" in text
    assert "No node refreshes this data yet" in text


def test_decision_map_age_of_an_unreadable_date_is_unknown() -> None:
    text = _notice("not-a-date", "2027-01-02T09:00:00Z")
    assert "The age of this data is <b>unknown</b>." in text
    assert "NaN" not in text


def test_decision_map_page_draws_the_notice_from_the_function() -> None:
    page = PAGE.read_text(encoding="utf-8")
    assert "snapshotNotice(D.asof, D.window, Date.now())" in page


def test_age_text_is_identical_in_both_pages() -> None:
    pattern = re.compile(r"function ageText\(.*?\n\}", re.DOTALL)
    map_match = pattern.search(PAGE.read_text(encoding="utf-8"))
    index_match = pattern.search(REPORTS_INDEX.read_text(encoding="utf-8"))
    assert map_match is not None, "ageText not found in decision map page"
    assert index_match is not None, "ageText not found in reports index page"
    assert map_match.group(0) == index_match.group(0)
