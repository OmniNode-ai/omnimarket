# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26927: one command check runs once per collector run, however many items bind it.

A ticket contract whose acceptance criteria each carry the same ``test_passes``
command (OMN-26656: 23 identical checks) paid the full test run once per
criterion, and the Done write outran the runtime verifier's 300 s limit. The
collector now memoises the outcome of a ``test_passes`` or pytest command check
per run (key: resolved command, cwd, PATH, node stage); every item still records
its own evidence row, and a failing shared command fails every item.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
)
from omnimarket.nodes.node_dod_verify.services import evidence_collector as ec_mod
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

_ITEM_COUNT = 23


def _items(check: dict[str, str]) -> list[dict[str, Any]]:
    return [
        {"id": f"dod-{n}", "description": f"criterion {n}", "checks": [dict(check)]}
        for n in range(_ITEM_COUNT)
    ]


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    """Argvs the fake runner saw; ``_EXIT[0]["value"]`` sets its exit code."""
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.setattr(ec_mod, "_invalid_check_value_reason", lambda *_a, **_k: None)
    seen: list[list[str]] = []
    exit_code = {"value": 0}

    def _fake_run(argv: list[str], **_kwargs: object) -> object:
        seen.append(argv)
        return type(
            "P", (), {"returncode": exit_code["value"], "stdout": "ok", "stderr": ""}
        )()

    monkeypatch.setattr(ec_mod, "_run_in_process_group", _fake_run)
    _EXIT.clear()
    _EXIT.append(exit_code)
    return seen


_EXIT: list[dict[str, int]] = []


def test_identical_test_passes_check_runs_once_and_every_item_is_verified(
    runs: list[list[str]],
) -> None:
    collector = EvidenceCollector()
    check = {"check_type": "test_passes", "check_value": "pytest tests/x.py -q"}

    results = [
        collector._check_evidence_item(item, "OMN-26927") for item in _items(check)
    ]

    assert len(runs) == 1, f"the shared command ran {len(runs)} times"
    assert len(results) == _ITEM_COUNT
    assert all(r.status is EnumEvidenceCheckStatus.VERIFIED for r in results)
    assert [r.evidence_id for r in results] == [f"dod-{n}" for n in range(_ITEM_COUNT)]


def test_failing_shared_command_fails_every_item(runs: list[list[str]]) -> None:
    _EXIT[0]["value"] = 1
    collector = EvidenceCollector()
    check = {"check_type": "test_passes", "check_value": "pytest tests/x.py -q"}

    results = [
        collector._check_evidence_item(item, "OMN-26927") for item in _items(check)
    ]

    assert len(runs) == 1
    assert all(r.status is EnumEvidenceCheckStatus.FAILED for r in results)


def test_other_command_checks_are_not_memoised(runs: list[list[str]]) -> None:
    collector = EvidenceCollector()
    check = {"check_type": "command", "command": "echo hello"}

    for item in _items(check):
        collector._check_evidence_item(item, "OMN-26927")

    assert len(runs) == _ITEM_COUNT


def test_distinct_commands_each_run(runs: list[list[str]]) -> None:
    collector = EvidenceCollector()
    for n in range(3):
        collector._check_evidence_item(
            {
                "id": f"d{n}",
                "description": "d",
                "checks": [
                    {"check_type": "test_passes", "check_value": f"pytest t{n}.py -q"}
                ],
            },
            "OMN-26927",
        )
    assert len(runs) == 3


def test_a_changed_timeout_ceiling_is_not_memoised(
    runs: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A different ceiling can turn the same command into a timeout, so it re-runs."""
    collector = EvidenceCollector()
    check = {"check_type": "test_passes", "check_value": "pytest tests/x.py -q"}
    item = _items(check)[0]

    monkeypatch.setenv("DOD_VERIFY_CHECK_TIMEOUT_S", "60")
    collector._check_evidence_item(item, "OMN-26927")
    monkeypatch.setenv("DOD_VERIFY_CHECK_TIMEOUT_S", "0.2")
    collector._check_evidence_item(item, "OMN-26927")

    assert len(runs) == 2
