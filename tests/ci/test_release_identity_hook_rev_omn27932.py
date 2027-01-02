# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27932: the check-release-identity hook rev stays off the release bound.

The dependency-pins check refuses a hook rev more than 14 release tags behind
omnibase_core. The check-release-identity hook needs a dev-merge tag that has
--context, and its rev must not fall behind dev-20270102080702, the tag it was
last moved to (OMN-28167).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_URL = "https://github.com/OmniNode-ai/omnibase_core"
FLOOR_STAMP = "20270102080702"
REV_PATTERN = re.compile(r"^dev-(?P<stamp>[0-9]{14})-[0-9a-f]{12}$")


def test_release_identity_hook_rev_is_at_or_past_the_floor() -> None:
    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text("utf-8"))
    revs = [
        repo["rev"]
        for repo in config["repos"]
        if repo["repo"] == CORE_URL
        and any(hook["id"] == "check-release-identity" for hook in repo["hooks"])
    ]
    assert len(revs) == 1, f"expected one check-release-identity block, got {revs}"
    match = REV_PATTERN.fullmatch(revs[0])
    assert match, f"check-release-identity rev {revs[0]} is not a dev-merge tag"
    assert match["stamp"] >= FLOOR_STAMP, f"rev {revs[0]} is behind dev-{FLOOR_STAMP}"
