# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-27585: the hosted gate's verifier-tag carries the contract_delivers rule.

The Repo Evidence Gate installs its verifier from the omnimarket dev-merge tag
the caller names as ``verifier-tag``. The contract_delivers narrowing shipped in
omnimarket#7428 (squash commit d4aeae3055, 2026-12-07T18:20:58Z); a verifier tag
cut before that merge ignores ``delivers`` and refuses a change that binds only
its delivered criteria with NO_ACCEPTANCE_CHECKS for the others. The tag stamp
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

#: omnimarket#7428 merged 2026-12-07T18:20:58Z; a tag stamped earlier cannot
#: hold the contract_delivers rule.
DELIVERS_STAMP_FLOOR = 20261207182058

_TAG = re.compile(r"^dev-(?P<stamp>[0-9]{14})-[0-9a-f]{12}$")


def _stamp(tag: str) -> int:
    match = _TAG.fullmatch(tag)
    assert match is not None, f"{tag!r} is not an omnimarket dev-merge tag"
    return int(match.group("stamp"))


def test_verifier_tag_is_cut_after_the_contract_delivers_rule_merged() -> None:
    job = yaml.safe_load(CALLER_PATH.read_text(encoding="utf-8"))["jobs"][
        "repo-evidence"
    ]
    tag = job["with"]["verifier-tag"]
    assert _stamp(tag) >= DELIVERS_STAMP_FLOOR, (
        f"verifier-tag {tag} predates omnimarket#7428; move it to a current "
        "omnimarket dev-merge tag"
    )


def test_stamp_reader_refuses_a_tag_cut_before_the_merge_and_admits_a_later_one() -> (
    None
):
    assert _stamp("dev-20261205222247-749417562ef5") < DELIVERS_STAMP_FLOOR
    assert _stamp("dev-20261215034248-3b0045affbf0") >= DELIVERS_STAMP_FLOOR
    with pytest.raises(AssertionError):
        _stamp("dev-20261215034248-3B0045AFFBF0")
