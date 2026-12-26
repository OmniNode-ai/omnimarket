# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The omnibase_infra checkout that holds the readers of the lab proof lane list (OMN-24239).

The readers are workflows and a resolver action of omnibase_infra; no installed package carries them.
``LANE_LIST_READER_CHECKOUT`` names the checkout, else it is the ``omnibase_infra`` directory beside a parent
of this repository (the registry layout). A test that asks for the checkout and finds none fails; it never skips.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# No OMNIBASE_ prefix on purpose: the suite strips that family from every test environment.
ROOT_ENV = "LANE_LIST_READER_CHECKOUT"
CHECKOUT_MARKER = "lane_list_reader"
RESOLVER = Path(".github") / "actions" / "resolve-lab-lane" / "resolve_lab_lane.py"
_REPO_ROOT = Path(__file__).resolve().parents[4]


def reader_checkout() -> Path:
    """The checkout of the lane list's readers; a missing one fails the test."""
    named = os.environ.get(ROOT_ENV, "")
    candidates = (
        [Path(named)]
        if named
        else [parent / "omnibase_infra" for parent in _REPO_ROOT.parents]
    )
    for candidate in candidates:
        if (candidate / RESOLVER).is_file():
            return candidate
    pytest.fail(
        f"no omnibase_infra checkout holds {RESOLVER}; name one in {ROOT_ENV}",
        pytrace=False,
    )
