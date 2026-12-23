# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk-gc units, deploy-agent launcher and lab-alarm installer keep no ratchet row (OMN-26584).

These omnibase_infra files hold no executable reader or writer of the ledger file, so the shipped
ratchet must hold no row for them: a row left behind lets the hit come back without the census
failing. The list is spelled here so the case runs with no other clone present.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_RATCHET = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_file_census_effect/ratchet.yaml"
)
_CLEARED = (
    "deploy/disk-gc/install-worktree-prune.sh",
    "deploy/disk-gc/onex-disk-gc.service",
    "deploy/disk-gc/onex-worktree-prune.service",
    "scripts/deploy-agent/deploy/deploy-agent-launch.sh",
    "scripts/launchd/install-lab-alarm.sh",
)


def _table() -> dict[str, dict[str, object]]:
    table: dict[str, dict[str, object]] = yaml.safe_load(
        _RATCHET.read_text(encoding="utf-8")
    )
    return table


@pytest.mark.parametrize("path", _CLEARED)
def test_a_cleared_infra_file_has_no_ratchet_row(path: str) -> None:
    rows = _table()["files"]["omnibase_infra"]
    assert isinstance(rows, dict)
    assert rows, "positive control: the repository still holds rows"
    assert path not in rows


def test_the_infra_total_equals_its_file_rows() -> None:
    table = _table()
    rows = table["files"]["omnibase_infra"]
    assert isinstance(rows, dict)
    assert table["ratchet"]["omnibase_infra"] == len(rows)
