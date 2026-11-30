# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26725: the hosted Done gate reads an integration proof and a behind clone.

Two gaps in one gate, each pinned with a known good and a known bad.

* An integration proof (``onex lab-work run``) waits for a lab receipt and so
  outruns the global per-check ceiling (300 s on the dev runtime), which left
  OMN-26117 and OMN-25827 with no verdict. The command declares its own wait
  with ``--timeout``; the collector reads that declaration as the item's
  budget. The global ceiling is not raised: every other command keeps it.
* A product clone that is only BEHIND its upstream, with a clean tree, is
  fast-forwarded before the verdict when the runtime declares
  ``DOD_VERIFY_REFRESH_PRODUCT_CLONE``; a dirty or diverged clone is still
  refused, never forced (OMN-26520).
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    INTEGRATION_PROOF_CAP_S,
    integration_proof_ceiling_s,
)

pytestmark = pytest.mark.unit

LAB_RUN = (
    'onex lab-work run --repo OmniNode-ai/omnimarket --sha "$(git rev-parse HEAD)" '
    "--lane l --kind test {extra}-- pytest -q"
)


def test_declared_timeout_is_the_item_budget() -> None:
    cmd = LAB_RUN.format(extra="--timeout 600 ")
    assert integration_proof_ceiling_s(cmd) == 630.0


def test_a_declared_budget_is_capped_below_the_dispatch_deadline() -> None:
    cmd = LAB_RUN.format(extra="--timeout 5000 ")
    assert integration_proof_ceiling_s(cmd) == INTEGRATION_PROOF_CAP_S
    assert INTEGRATION_PROOF_CAP_S < 600.0 + 1000


def test_lab_run_without_a_declared_timeout_takes_the_cap() -> None:
    assert integration_proof_ceiling_s(LAB_RUN.format(extra="")) == (
        INTEGRATION_PROOF_CAP_S
    )


@pytest.mark.parametrize(
    "cmd",
    [
        "uv run pytest tests/ -q",
        "echo onex lab-work run is only text",
        "bash -c 'onexlab-work run --timeout 900'",
    ],
)
def test_any_other_command_has_no_declared_budget(cmd: str) -> None:
    assert integration_proof_ceiling_s(cmd) is None


def _stub_onex(tmp_path: Path, seconds: int) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "onex"
    stub.write_text(f"#!/bin/sh\nsleep {seconds}\necho proof-receipt\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return bindir


def _item(command: str) -> dict[str, object]:
    return {
        "id": "dod-omn26725-integration-proof",
        "description": "integration proof",
        "checks": [{"check_type": "command", "check_value": command}],
    }


@pytest.fixture
def collector(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> EvidenceCollector:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.setenv("DOD_VERIFY_CHECK_TIMEOUT_S", "1")
    monkeypatch.delenv("DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE", raising=False)
    monkeypatch.delenv("DOD_VERIFY_REFRESH_PRODUCT_CLONE", raising=False)
    return EvidenceCollector()


def test_integration_proof_over_the_global_ceiling_reaches_a_verdict(
    collector: EvidenceCollector,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    bindir = _stub_onex(tmp_path, seconds=2)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    result = collector._check_evidence_item(
        _item("onex lab-work run --timeout 5 --kind test -- pytest"), "OMN-26725"
    )

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message


def test_a_command_with_no_declared_budget_still_hits_the_global_ceiling(
    collector: EvidenceCollector,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Known bad: the ceiling is not raised for anything that did not declare one."""
    bindir = _stub_onex(tmp_path, seconds=2)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    result = collector._check_evidence_item(
        _item("onex somethingelse --timeout 5"), "OMN-26725"
    )

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert (
        result.unverifiable_cause is EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED
    )


# ---- clone refresh ---------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return proc.stdout.strip()


def _origin_and_stale_clone(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare", "--initial-branch=dev", ".")
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "--initial-branch=dev", ".")
    _git(seed, "config", "user.email", "t@t.invalid")
    _git(seed, "config", "user.name", "t")
    (seed / "marker.txt").write_text("v1\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "first")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-u", "origin", "dev")
    stale = tmp_path / "stale"
    _git(tmp_path, "clone", str(origin), str(stale))
    _git(stale, "config", "user.email", "t@t.invalid")
    _git(stale, "config", "user.name", "t")
    (seed / "proof.txt").write_text("the work under adjudication\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "second")
    _git(seed, "push", "origin", "dev")
    return seed, stale


def _clone_item(cwd: Path) -> dict[str, object]:
    return {
        "id": "dod-omn26725-clone",
        "description": "behaviour check bound to a product clone",
        "checks": [
            {
                "check_type": "test_passes",
                "command": "test -f proof.txt",
                "cwd": str(cwd),
            }
        ],
    }


def test_behind_clean_clone_is_fast_forwarded_before_verify(
    collector: EvidenceCollector,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _seed, stale = _origin_and_stale_clone(tmp_path)
    monkeypatch.setenv("DOD_VERIFY_REFRESH_PRODUCT_CLONE", "1")

    result = collector._check_evidence_item(_clone_item(stale), "OMN-26725")

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert (stale / "proof.txt").is_file()


def test_behind_clone_is_not_touched_when_the_runtime_declares_no_refresh(
    collector: EvidenceCollector, tmp_path: Path
) -> None:
    _seed, stale = _origin_and_stale_clone(tmp_path)

    result = collector._check_evidence_item(_clone_item(stale), "OMN-26725")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert not (stale / "proof.txt").exists()


def test_dirty_behind_clone_is_refused_not_forced(
    collector: EvidenceCollector,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _seed, stale = _origin_and_stale_clone(tmp_path)
    (stale / "marker.txt").write_text("local edit\n")
    monkeypatch.setenv("DOD_VERIFY_REFRESH_PRODUCT_CLONE", "1")

    result = collector._check_evidence_item(_clone_item(stale), "OMN-26725")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert result.message is not None
    assert "PRODUCT_CLONE_NOT_FRESH" in result.message
    assert (stale / "marker.txt").read_text() == "local edit\n"


def test_diverged_clone_is_refused_not_forced(
    collector: EvidenceCollector,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _seed, stale = _origin_and_stale_clone(tmp_path)
    (stale / "local.txt").write_text("local commit\n")
    _git(stale, "add", "-A")
    _git(stale, "commit", "-m", "local")
    head = _git(stale, "rev-parse", "HEAD")
    monkeypatch.setenv("DOD_VERIFY_REFRESH_PRODUCT_CLONE", "1")

    result = collector._check_evidence_item(_clone_item(stale), "OMN-26725")

    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert _git(stale, "rev-parse", "HEAD") == head
