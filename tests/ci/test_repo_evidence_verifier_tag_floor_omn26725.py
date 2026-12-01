# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26725: the caller's verifier-tag is not a month-old omnimarket dev-merge tag.

The hosted Done gate installs its verifier from the omnimarket dev-merge tag the
caller names. The caller named dev-20261101000200-949993edf3b7 for a month, so
checks that pass on the lab were refused by a verifier that predates the Done
gate fixes. The tag stamp (UTC, YYYYMMDDHHMMSS) must not fall below the floor.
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

#: The first omnimarket dev-merge tag cut on 2026-11-30, when the month-old pin was
#: measured refusing evidence that passes 6 of 6 on the lab (OMN-26725).
VERIFIER_TAG_STAMP_FLOOR = 20261130000000

_TAG = re.compile(r"^dev-(?P<stamp>[0-9]{14})-[0-9a-f]{12}$")


def _stamp(tag: str) -> int:
    match = _TAG.fullmatch(tag)
    assert match is not None, f"{tag!r} is not an omnimarket dev-merge tag"
    return int(match.group("stamp"))


def test_verifier_tag_is_not_older_than_the_floor() -> None:
    job = yaml.safe_load(CALLER_PATH.read_text(encoding="utf-8"))["jobs"][
        "repo-evidence"
    ]
    tag = job["with"]["verifier-tag"]
    assert _stamp(tag) >= VERIFIER_TAG_STAMP_FLOOR, (
        f"verifier-tag {tag} predates the floor; move it to the newest omnimarket "
        "dev-merge tag"
    )


def test_stamp_reader_refuses_the_month_old_tag_and_admits_a_newer_one() -> None:
    assert _stamp("dev-20261101000200-949993edf3b7") < VERIFIER_TAG_STAMP_FLOOR
    assert _stamp("dev-20261201000232-2b39688dc501") >= VERIFIER_TAG_STAMP_FLOOR
    with pytest.raises(AssertionError):
        _stamp("dev-20261201000232-2B39688DC501")
