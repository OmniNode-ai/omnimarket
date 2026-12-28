# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856: the local Done gate names its phases and bounds each one.

The Temporal closer's local gate gave no output for 580 to 590 s (rc=124) on two
contracts holding one trivial pytest command each, and the stuck phase could not be
named. The gate now writes one start and one end line per phase (ticket read, clone
freshness, each item) with elapsed seconds to stderr, and a phase past its bound ends
the gate with a typed result naming the phase and the elapsed time.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.model_operating_limits import ModelDodVerifyGateLimits
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_dod_verify.services.gate_phase_trace import (
    PHASE_BOUND_MARKER,
    GatePhaseBoundExceeded,
    GatePhaseTrace,
)
from tests.helpers.operating_limits import LimitsStore

pytestmark = pytest.mark.unit

_ITEM_BOUND_S = 0.5
_LIMITS = ModelDodVerifyGateLimits(
    ticket_read_bound_s=60, clone_freshness_bound_s=150, item_bound_s=_ITEM_BOUND_S
)
_HANG_S = 6.0


class _Collector(EvidenceCollector):
    """Real item loop; the check body is a sleep per item id."""

    sleeps: dict[str, float] = {}
    started: list[str] = []

    def _check_evidence_item(
        self,
        item: dict[str, Any],
        ticket_id: str,
        contract_path: Path | None = None,
    ) -> ModelEvidenceCheckResult:
        type(self).started.append(item["id"])
        time.sleep(type(self).sleeps.get(item["id"], 0.0))
        return ModelEvidenceCheckResult(
            evidence_id=item["id"],
            description=item["id"],
            status=EnumEvidenceCheckStatus.VERIFIED,
            message="ok",
        )

    def _live_pr_checks_for_item(self, *_a: Any, **_k: Any) -> list[Any]:
        return []

    def _apply_must_fail_control(self, *a: Any, **_k: Any) -> list[Any]:
        return list(a[3])


def _contract(tmp_path: Path, ids: list[str]) -> str:
    path = tmp_path / "OMN-25856.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "ticket_id": "OMN-25856",
                "summary": "s",
                "is_seam_ticket": False,
                "interface_change": False,
                "dod_evidence": [
                    {
                        "id": i,
                        "description": i,
                        "checks": [{"check_type": "command", "check_value": "true"}],
                    }
                    for i in ids
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def _collect(
    tmp_path: Path,
    ids: list[str],
    sleeps: dict[str, float],
    audience: EnumDodVerifyExecutionAudience,
) -> list[ModelEvidenceCheckResult]:
    _Collector.sleeps = sleeps
    _Collector.started = []
    return _Collector().collect(
        "OMN-25856", _contract(tmp_path, ids), execution_audience=audience
    )


@pytest.fixture(autouse=True)
def _env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    operating_limits_store: LimitsStore,
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    operating_limits_store.records["dod_verify_gate_limits"] = _LIMITS.model_dump()


def test_phase_writes_start_and_end_lines_with_elapsed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    trace = GatePhaseTrace(_LIMITS)
    with trace.phase("item:a", "item"):
        pass
    err = capsys.readouterr().err
    assert "phase=item:a start" in err
    assert "phase=item:a end elapsed=" in err


def test_phase_past_its_bound_raises_typed_naming_phase_and_elapsed() -> None:
    trace = GatePhaseTrace(_LIMITS)
    started = time.monotonic()
    with pytest.raises(GatePhaseBoundExceeded) as caught, trace.phase("item:a", "item"):
        time.sleep(_HANG_S)
    assert time.monotonic() - started < _HANG_S - 2
    assert caught.value.phase == "item:a"
    assert caught.value.elapsed_s >= _ITEM_BOUND_S
    assert PHASE_BOUND_MARKER in str(caught.value)


def test_local_gate_ends_with_typed_result_naming_the_stuck_item(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    started = time.monotonic()
    results = _collect(
        tmp_path,
        ["fast", "stuck", "after"],
        {"stuck": _HANG_S},
        EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE,
    )
    assert time.monotonic() - started < _HANG_S - 2
    err = capsys.readouterr().err
    assert "phase=item:fast end elapsed=" in err
    assert "phase=item:stuck bound-exceeded elapsed=" in err
    by_id = {r.evidence_id: r for r in results}
    assert by_id["fast"].status is EnumEvidenceCheckStatus.VERIFIED
    stuck = by_id["stuck"]
    assert stuck.status is not EnumEvidenceCheckStatus.VERIFIED
    assert stuck.unverifiable_cause is (
        EnumEvidenceUnverifiableCause.GATE_PHASE_BOUND_EXCEEDED
    )
    assert PHASE_BOUND_MARKER in stuck.message
    assert "phase=item:stuck" in stuck.message
    assert "elapsed=" in stuck.message
    # the gate ended: the later item is reported unstarted, never as a pass
    assert "after" not in _Collector.started
    assert by_id["after"].status is not EnumEvidenceCheckStatus.VERIFIED
    assert PHASE_BOUND_MARKER in by_id["after"].message


def test_positive_control_in_bound_items_all_verify_and_emit_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results = _collect(
        tmp_path,
        ["a", "b"],
        {},
        EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE,
    )
    assert [r.status for r in results] == [EnumEvidenceCheckStatus.VERIFIED] * 2
    err = capsys.readouterr().err
    assert "phase=item:a end" in err
    assert "phase=item:b end" in err


def test_hosted_audience_is_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results = _collect(
        tmp_path,
        ["a"],
        {"a": _ITEM_BOUND_S + 0.3},
        EnumDodVerifyExecutionAudience.HOSTED,
    )
    assert results[0].status is EnumEvidenceCheckStatus.VERIFIED
    assert "phase=" not in capsys.readouterr().err
