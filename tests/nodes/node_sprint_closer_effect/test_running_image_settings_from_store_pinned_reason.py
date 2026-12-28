# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hold of a ``lock_pin`` repository names the unread running-image setting.

When a repository whose running receipt is ``lock_pin`` cannot be judged because a
running-image setting is unread, the hold reason names that setting and says
"not read", no Done is written and no cluster command runs.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_sprint_closer_effect import closeout_seam
from tests.nodes.node_sprint_closer_effect.test_running_image_settings_from_store import (
    ADDRESS_NAME,
    RECORD,
    _decide,
    _Seam,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "case",
    ["record", "address"],
)
def test_running_image_settings_from_store_pinned_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    world = closeout_seam.World(tmp_path, monkeypatch, "omnibase_core", "lock_pin")
    seam = _Seam(monkeypatch)
    if case == "record":
        seam.store.documents.clear()
        named = RECORD
    else:
        seam.store.address = None
        named = ADDRESS_NAME
    outcome, linear = _decide("run_ticket", world, monkeypatch, capsys)
    closeout_seam.assert_held(outcome, linear, named, "not read")
    assert seam.commands == []
