# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-21504: a large contract gets a verdict for every check inside its budget.

A contract citing 131 checks of about 10 s each, run one at a time, outlasts the
540 s start-command budget and leaves about half of them unrun. Time is scaled
by 1/50 here: 0.2 s per recorded check and a 10.8 s budget.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services import evidence_collector
from omnimarket.nodes.node_dod_verify.services.check_concurrency import (
    ModelCheckConcurrency,
    load_check_concurrency,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import dispatch_budget
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

_CONTRACT = yaml.safe_load(
    (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_dod_verify/contract.yaml"
    ).read_text(encoding="utf-8")
)

_SCALE = 50
_CHECKS = 131
_CHECK_SECONDS = 10 / _SCALE
_BUDGET_SECONDS = 540 / _SCALE


class _Recorder:
    """Stands in for the subprocess: each command takes its recorded duration."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = 0
        self.peak = 0
        self.commands: list[str] = []

    def __call__(self, argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        with self._lock:
            self._running += 1
            self.peak = max(self.peak, self._running)
            self.commands.append(argv[-1])
        time.sleep(_CHECK_SECONDS)
        with self._lock:
            self._running -= 1
        return subprocess.CompletedProcess(argv, 0, "ok", "")


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Recorder:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    fake = _Recorder()
    monkeypatch.setattr(evidence_collector, "_run_in_process_group", fake)
    return fake


def _collect(tmp_path: Path, commands: list[str]) -> list[ModelEvidenceCheckResult]:
    contract = tmp_path / "OMN-21504.yaml"
    contract.write_text(
        yaml.safe_dump(
            {
                "ticket_id": "OMN-21504",
                "dod_evidence": [
                    {
                        "id": f"dod-recorded-{n:03d}",
                        "description": f"recorded check {n}",
                        "checks": [{"check_type": "command", "command": command}],
                    }
                    for n, command in enumerate(commands)
                ],
            }
        ),
        encoding="utf-8",
    )
    with dispatch_budget(_BUDGET_SECONDS):
        results = EvidenceCollector().collect("OMN-21504", contract_path=str(contract))
    return [r for r in results if r.evidence_id.startswith("dod-recorded-")]


def test_every_check_of_a_large_contract_gets_a_verdict_inside_the_budget(
    recorder: _Recorder, tmp_path: Path
) -> None:
    commands = [f"true recorded-check-{n}" for n in range(_CHECKS)]

    results = _collect(tmp_path, commands)

    skipped = [r for r in results if r.status is EnumEvidenceCheckStatus.SKIPPED]
    assert not skipped, f"{len(skipped)} of {_CHECKS} checks were reported SKIPPED"
    assert [r.evidence_id for r in results] == [
        f"dod-recorded-{n:03d}" for n in range(_CHECKS)
    ]
    assert sorted(recorder.commands) == sorted(commands)
    assert {r.status for r in results} == {EnumEvidenceCheckStatus.VERIFIED}
    assert 1 < recorder.peak <= load_check_concurrency(_CONTRACT).max_concurrent_items


def test_items_sharing_one_test_command_run_it_once(
    recorder: _Recorder, tmp_path: Path
) -> None:
    results = _collect(tmp_path, ["pytest tests/shared.py"] * 6)

    assert len(results) == 6
    assert recorder.commands == ["pytest tests/shared.py"]


def test_the_settings_store_record_replaces_the_contract_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_dod_verify.services import check_concurrency

    def stored(
        overlay_id: str, model: type[ModelCheckConcurrency], *a: Any, **kw: Any
    ) -> Any:
        assert overlay_id == "node_dod_verify_check_concurrency"
        return load_store_setting(
            overlay_id, model, explicit={"max_concurrent_items": 1}
        )

    monkeypatch.setattr(check_concurrency, "load_store_setting", stored)

    assert load_check_concurrency(_CONTRACT).max_concurrent_items == 1
