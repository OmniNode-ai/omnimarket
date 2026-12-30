# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26611 AC5: the Mac timings record holds before and after times for the four
onex TUI tabs, measured on an Apple Silicon Mac, with every after time under 1 s.

Failure modes each check catches: the record is absent (the merge base has none);
it was measured on another platform; a tab's before time was never recorded; a
tab's after time, shown or filled, is 1 second or more.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

RECORD = (
    Path(__file__).resolve().parents[2]
    / "contracts"
    / "evidence"
    / "OMN-26611"
    / "clean-mac-timings.json"
)
TABS = ("config", "model", "delegation", "dashboard")
LIMIT_SECONDS = 1.0


def _record() -> dict[str, Any]:
    assert RECORD.is_file(), f"no AC5 Mac timings record at {RECORD}"
    loaded: dict[str, Any] = json.loads(RECORD.read_text(encoding="utf-8"))
    return loaded


def test_the_record_was_measured_on_an_apple_silicon_mac() -> None:
    record = _record()
    assert (record["platform"], record["machine"]) == ("Darwin", "arm64")


@pytest.mark.parametrize("tab", TABS)
def test_each_tab_has_a_before_time_and_fills_in_under_one_second_after(
    tab: str,
) -> None:
    record = _record()
    before = record["before"][tab]
    assert before["shown"] is not None, (tab, before)
    assert before["filled"] is not None, (tab, before)
    after = record["after"][tab]
    assert after["shown"] < LIMIT_SECONDS, (tab, after)
    assert after["filled"] < LIMIT_SECONDS, (tab, after)
