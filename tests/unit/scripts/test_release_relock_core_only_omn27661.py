# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Release relock proof: retired sibling folded into core (OMN-27661).

RULING 2026-11-03T18:02:39Z: omnibase_compat is retired and folded into
omnibase_core, so the release relock scope is exactly {"omnibase-infra",
"omnibase-core"}.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from omnimarket.handlers import release_relock as rr

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
HANDLER_SOURCE = REPO_ROOT / "src" / "omnimarket" / "handlers" / "release_relock.py"
RELEASE_CUT = REPO_ROOT / ".github" / "workflows" / "release-cut.yml"

_RETIRED = re.compile("omnibase[_-]" + "compat", re.I)


@pytest.mark.unit
def test_siblings_are_exactly_infra_and_core() -> None:
    assert frozenset({"omnibase-infra", "omnibase-core"}) == rr.SIBLINGS


@pytest.mark.unit
def test_handler_and_workflow_carry_no_retired_sibling() -> None:
    for path in (HANDLER_SOURCE, RELEASE_CUT):
        text = path.read_text(encoding="utf-8")
        assert _RETIRED.search(text) is None, f"retired sibling found in {path}"


@pytest.mark.unit
def test_marker_relocks_sorted_core_only_siblings() -> None:
    marker = json.loads(rr.marker_text("1.0.0"))
    assert marker["relocked"] == ["omnibase-core", "omnibase-infra"]
