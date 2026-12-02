# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26725: a read-only product clone is measured, not called unknown.

Recorded on dev 2026-12-02 (runtime recreated 11:07:49Z): ``/app/omnibase_infra``
at 18215857f9a5 with upstream ``origin/dev`` is mounted ``ro``; ``git fetch
--quiet origin dev`` exits 255 with ``cannot open '.git/FETCH_HEAD': Read-only
file system``; ``git rev-list --count HEAD..origin/dev`` answers 0. The pin file
was absent, so the live path ran, the fetch failure returned UNKNOWN before any
count was taken, and every check logged ``behind=None`` and was refused.
Known good: a clone at its tracking ref is verified. Known bad: a clone behind
its tracking ref, and a fetch that failed for any other reason, are still refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest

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

RO_STDERR = "error: cannot open '.git/FETCH_HEAD': Read-only file system"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    for name in (
        "DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE",
        "DOD_VERIFY_REFRESH_PRODUCT_CLONE",
        "DOD_VERIFY_PRODUCT_CLONE_PIN_FILE",
        "DOD_VERIFY_REQUIRE_EXACT_PRODUCT_CLONE_PIN",
    ):
        monkeypatch.delenv(name, raising=False)


def _failing_fetch(stderr: str) -> EvidenceCollector:
    collector = EvidenceCollector()
    real = collector._run_git

    def _run(repo: Path, *args: str) -> tuple[int, str, str]:
        if args and args[0] == "fetch":
            return 255, "", stderr
        return real(repo, *args)

    collector._run_git = _run  # type: ignore[method-assign]
    return collector


def test_read_only_clone_at_its_tracking_ref_is_verified(tmp_path: Path) -> None:
    _seed, clone = _origin_and_stale_clone(tmp_path)
    _git(clone, "pull", "--ff-only")
    collector = _failing_fetch(RO_STDERR)

    result = collector._check_evidence_item(_clone_item(clone), "OMN-26725")

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert result.product_clones[0].behind_count == 0


def test_read_only_clone_behind_its_tracking_ref_is_still_refused(
    tmp_path: Path,
) -> None:
    _seed, clone = _origin_and_stale_clone(tmp_path)
    _git(clone, "fetch", "--quiet", "origin", "dev")
    collector = _failing_fetch(RO_STDERR)

    result = collector._check_evidence_item(_clone_item(clone), "OMN-26725")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert "PRODUCT_CLONE_NOT_FRESH" in (result.message or "")
    assert not (clone / "proof.txt").exists()


def test_a_fetch_that_failed_for_another_reason_is_still_unknown(
    tmp_path: Path,
) -> None:
    _seed, clone = _origin_and_stale_clone(tmp_path)
    _git(clone, "pull", "--ff-only")
    collector = _failing_fetch("fatal: unable to access: Could not resolve host")

    result = collector._check_evidence_item(_clone_item(clone), "OMN-26725")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert "PRODUCT_CLONE_NOT_FRESH" in (result.message or "")
