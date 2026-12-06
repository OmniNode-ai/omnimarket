# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26934: the hosted gate's verifier-tag carries the merged delivered_by rule.

The Repo Evidence Gate installs its verifier from the omnimarket dev-merge tag
the caller names as ``verifier-tag``. The delivered_by rule merged in
omnimarket#7374 (squash commit 5190b54fb5, 2026-12-05T19:25Z); a verifier tag
cut before that merge answers "pinned verifier tag lacks delivered_by support"
and refuses every change that binds a criterion as delivered_by. The tag stamp
(UTC, YYYYMMDDHHMMSS) must not fall below that merge.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CALLER_PATH = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "workflows"
    / "call-repo-evidence-gate.yml"
)

#: omnimarket#7374 merged 2026-12-05T19:25:00Z; a tag stamped earlier cannot
#: hold the delivered_by rule.
DELIVERED_BY_STAMP_FLOOR = 20261205192500

#: omnibase_core#2403 (squash commit 8d3e8407c, tag dev-20261201095312-8d3e8407c315)
#: made the reusable declare DOD_VERIFY_START_BUDGET_S=540 for the verifier. A verifier
#: cut after omnimarket#7425-era code refuses to start without it
#: ("DISPATCH_BUDGET_NOT_DECLARED"), so a reusable pin stamped earlier fails
#: repo-evidence / dod-verify on every change.
REUSABLE_BUDGET_STAMP_FLOOR = 20261201095312

_TAG = re.compile(r"^dev-(?P<stamp>[0-9]{14})-[0-9a-f]{12}$")


def _stamp(tag: str) -> int:
    match = _TAG.fullmatch(tag)
    assert match is not None, f"{tag!r} is not an omnimarket dev-merge tag"
    return int(match.group("stamp"))


def test_verifier_tag_is_cut_after_the_delivered_by_rule_merged() -> None:
    job = yaml.safe_load(CALLER_PATH.read_text(encoding="utf-8"))["jobs"][
        "repo-evidence"
    ]
    tag = job["with"]["verifier-tag"]
    assert _stamp(tag) >= DELIVERED_BY_STAMP_FLOOR, (
        f"verifier-tag {tag} predates omnimarket#7374; move it to a current "
        "omnimarket dev-merge tag"
    )


def test_stamp_reader_refuses_a_tag_cut_before_the_merge_and_admits_a_later_one() -> (
    None
):
    assert _stamp("dev-20261101000200-949993edf3b7") < DELIVERED_BY_STAMP_FLOOR
    assert _stamp("dev-20261205222247-749417562ef5") >= DELIVERED_BY_STAMP_FLOOR
    with pytest.raises(AssertionError):
        _stamp("dev-20261205222247-749417562EF5")


def test_reusable_pin_declares_the_verifier_start_budget() -> None:
    job = yaml.safe_load(CALLER_PATH.read_text(encoding="utf-8"))["jobs"][
        "repo-evidence"
    ]
    ref = job["uses"].split("@", 1)[1].split()[0]
    assert _stamp(ref) >= REUSABLE_BUDGET_STAMP_FLOOR, (
        f"receipt-gate reusable {ref} predates omnibase_core#2403, which declares "
        "DOD_VERIFY_START_BUDGET_S; the delivered_by verifier refuses to start "
        "without it (DISPATCH_BUDGET_NOT_DECLARED)"
    )
    assert _stamp("dev-20261122081426-c5dc44467b01") < REUSABLE_BUDGET_STAMP_FLOOR
