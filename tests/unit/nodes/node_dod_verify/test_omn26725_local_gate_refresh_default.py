# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26725: the local Done gate fast-forwards a behind clone by default.

The collector's fast-forward is set by no caller, so dev moving every 10 to 20
minutes left local Done-gate checks skipped with PRODUCT_CLONE_NOT_FRESH. The
CLI now defaults ``DOD_VERIFY_REFRESH_PRODUCT_CLONE`` on for the
``local_done_gate`` audience (an explicit value wins; hosted is unchanged).
Known bad: without the default, the same behind clone is skipped.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience as Audience,
)
from omnimarket.nodes.node_dod_verify.__main__ import (
    apply_execution_audience_defaults,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from tests.unit.nodes.node_dod_verify.test_omn26725_clone_refresh_and_proof_budget import (
    _clone_item,
    _git,
    _origin_and_stale_clone,
)

pytestmark = pytest.mark.unit

ENV = "DOD_VERIFY_REFRESH_PRODUCT_CLONE"


def _sub(root: Path, name: str) -> Path:
    d = root / name
    d.mkdir()
    return d


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.delenv("DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE", raising=False)
    monkeypatch.delenv(ENV, raising=False)


def test_local_done_gate_defaults_the_refresh_on() -> None:
    apply_execution_audience_defaults(Audience.LOCAL_DONE_GATE)
    assert os.environ[ENV] == "1"


def test_explicit_zero_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "0")
    apply_execution_audience_defaults(Audience.LOCAL_DONE_GATE)
    assert os.environ[ENV] == "0"


def test_hosted_is_unchanged() -> None:
    apply_execution_audience_defaults(Audience.HOSTED)
    assert ENV not in os.environ


def test_local_gate_runs_the_check_on_a_behind_clone(tmp_path: Path) -> None:
    _seed, stale = _origin_and_stale_clone(tmp_path)
    apply_execution_audience_defaults(Audience.LOCAL_DONE_GATE)
    result = EvidenceCollector()._check_evidence_item(_clone_item(stale), "OMN-26725")
    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message


def test_local_gate_still_refuses_dirty_and_diverged(tmp_path: Path) -> None:
    _seed, dirty = _origin_and_stale_clone(_sub(tmp_path, "a"))
    (dirty / "marker.txt").write_text("local edit\n")
    _seed2, diverged = _origin_and_stale_clone(_sub(tmp_path, "b"))
    (diverged / "local.txt").write_text("x\n")
    _git(diverged, "add", "-A")
    _git(diverged, "commit", "-m", "local")
    apply_execution_audience_defaults(Audience.LOCAL_DONE_GATE)
    collector = EvidenceCollector()
    for clone in (dirty, diverged):
        result = collector._check_evidence_item(_clone_item(clone), "OMN-26725")
        assert result.status is EnumEvidenceCheckStatus.SKIPPED
        assert "PRODUCT_CLONE_NOT_FRESH" in (result.message or "")
        assert not (clone / "proof.txt").exists()


def test_canonical_omnimarket_clone_is_never_fast_forwarded(
    tmp_path: Path,
) -> None:
    """The OMN-14060 drift guard compares the venv to this clone's HEAD."""
    _seed, stale = _origin_and_stale_clone(_sub(tmp_path, "c"))
    canonical = tmp_path / "omnimarket"
    canonical.symlink_to(stale)
    os.environ["OMNI_HOME"] = str(tmp_path)
    apply_execution_audience_defaults(Audience.LOCAL_DONE_GATE)
    result = EvidenceCollector()._check_evidence_item(
        _clone_item(canonical), "OMN-26725"
    )
    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert not (stale / "proof.txt").exists()
