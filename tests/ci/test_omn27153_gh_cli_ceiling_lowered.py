# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27153 AC3: the first batch of direct gh call sites moved to the GitHub effect nodes.

The effect-bypass ceiling's omnimarket ``gh_cli`` row was 283 at the merge base of this change. The scanner now also counts the
constant-named gh binary of the host reader (AC2), so a ceiling at most 20 below the merge base means at least 20 sites moved.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MERGE_BASE_GH_CLI = 283
FIRST_BATCH_MIN = 20


def test_the_gh_cli_ceiling_is_at_least_twenty_below_the_merge_base() -> None:
    doc = yaml.safe_load(
        (ROOT / ".onex_ratchets/effect_bypass_ceiling.yaml").read_text(encoding="utf-8")
    )
    ceiling = doc["repositories"]["omnimarket"]["counts"]["gh_cli"]
    assert ceiling <= MERGE_BASE_GH_CLI - FIRST_BATCH_MIN
