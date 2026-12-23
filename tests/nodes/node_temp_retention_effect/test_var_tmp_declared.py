# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared retention ages out old ``/var/tmp`` entries and keeps what other services own (OMN-28172).

The declared row is run as it stands, patterns and windows included, against a copy of the folder: only the
root's path is moved under the test's own directory.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
    load_bounds,
    load_overlay,
    run_pass,
)

pytestmark = pytest.mark.unit

OVERLAY = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_temp_retention_effect/overlay.yaml"
)
DECLARED_ROOT = "/var/tmp"

OLD_ENTRIES = ("p2dodv.Br35HW", "sampler.out", "onex-prepr-scratch")
PROTECTED_ENTRIES = (
    "onex-prepr",
    "onex-lane-guard",
    "systemd-private-0123abcd-polkit.service-eoL5a6",
)
LOCK_ENTRIES = ("pass.lock", "pass.lck", "lock")


def test_old_entries_age_out_and_protected_folders_stay(tmp_path: Path) -> None:
    # The first declared row is the host the criterion is about; public lines added here name no host.
    row = load_overlay(str(OVERLAY)).hosts[0]
    declared = [root for root in row.temp_roots if root.path == DECLARED_ROOT]
    assert len(declared) == 1, f"the row declares no {DECLARED_ROOT} temp root"

    root = tmp_path.resolve() / "var" / "tmp"
    for name in (*OLD_ENTRIES, *PROTECTED_ENTRIES):
        (root / name / "inner").mkdir(parents=True)
        (root / name / "inner" / "file").write_text("x", encoding="utf-8")
    for name in LOCK_ENTRIES:
        (root / name).write_text("", encoding="utf-8")
    copied = row.model_copy(
        update={
            "temp_roots": (declared[0].model_copy(update={"path": str(root)}),),
            "store_ceilings": (),
        }
    )

    result = run_pass(
        copied,
        load_bounds(),
        now=time.time() + (row.windows.retain_hours + 1) * 3600,
        uid=os.getuid(),
        references=ProcessReferences,
        used_percent=lambda _path: 0.0,
    )

    assert not result.errors
    assert sorted(result.removed) == sorted(str(root / name) for name in OLD_ENTRIES)
    assert sorted(item.name for item in root.iterdir()) == sorted(
        (*PROTECTED_ENTRIES, *LOCK_ENTRIES)
    )
