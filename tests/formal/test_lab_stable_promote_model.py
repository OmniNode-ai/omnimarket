# SPDX-License-Identifier: MIT
"""OMN-27239: the lab stable promote model, its TLC results and its verdict agree.

The two design configs must pass; each mutant and witness config must end in the
TLC violation of the one property it targets; the committed digests must match.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO / "formal" / "lab_stable_promote"
RESULTS = MODEL_DIR / "results"

DESIGNS = ("base", "base_rollback_at_quota")
VIOLATIONS = {
    "M1_no_fence": ("Invariant OneConsumer", 12),
    "M2_no_watchdog": ("Temporal property Settles", 13),
    "M3_no_quiesce": ("Invariant OneConsumer", 12),
    "M4_no_rollforward": ("Temporal property Settles", 13),
    "wit_promoted": ("Invariant NotPromoted", 12),
    "wit_restored": ("Invariant NotRestored", 12),
    "wit_stale_refused": ("Invariant NotStaleRefused", 12),
    "wit_watchdog_used": ("Invariant NotWatchdogUsed", 12),
    "wit_rolled_back_at_quota": ("Invariant NotRolledBackAtQuota", 12),
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("design", DESIGNS)
def test_design_run_passes(design: str) -> None:
    out = _read(RESULTS / f"{design}.out")
    assert "Model checking completed. No error has been found." in out
    assert out.splitlines()[-1] == "exit=0"
    cfg = _read(MODEL_DIR / f"{design}.cfg").splitlines()
    for prop in (
        "INVARIANT OneConsumer",
        "INVARIANT SettledConsistent",
        "PROPERTY Settles",
    ):
        assert prop in cfg


@pytest.mark.parametrize("name", sorted(VIOLATIONS))
def test_violation_names_its_property(name: str) -> None:
    prop, code = VIOLATIONS[name]
    out = _read(RESULTS / f"{name}.out")
    assert prop.split(" ", 1)[1].split(" ", 1)[-1] in out
    assert out.splitlines()[-1] == f"exit={code}"
    summary = _read(RESULTS / "SUMMARY.txt")
    assert any(
        ln.startswith(f"{name} ") and f"result=VIOLATED {prop}" in ln
        for ln in summary.splitlines()
    )


def test_summary_digests_match_committed_files() -> None:
    summary = _read(RESULTS / "SUMMARY.txt").splitlines()
    assert (
        f"model: LabStablePromote.tla sha256={_sha(MODEL_DIR / 'LabStablePromote.tla')}"
        in summary
    )
    for name in [*DESIGNS, *VIOLATIONS]:
        assert any(
            ln.startswith(f"{name} ")
            and f"cfg_sha256={_sha(MODEL_DIR / f'{name}.cfg')}" in ln
            and f"out_sha256={_sha(RESULTS / f'{name}.out')}" in ln
            for ln in summary
        ), name


def test_verdict_names_requirements_and_summary() -> None:
    text = _read(MODEL_DIR / "VERDICT.txt")
    assert "formal/lab_stable_promote/results/SUMMARY.txt" in text
    for mutant in (
        "M1_no_fence",
        "M2_no_watchdog",
        "M3_no_quiesce",
        "M4_no_rollforward",
    ):
        assert mutant in text


def test_model_directory_holds_no_shell_script() -> None:
    """The canonical-file-shape ratchet refuses a new shell script anywhere (OMN-21332)."""
    scripts = sorted(p.name for p in MODEL_DIR.rglob("*.sh"))
    assert scripts == []


def test_run_command_is_documented_without_a_script() -> None:
    readme = _read(MODEL_DIR / "README.txt")
    assert "tlc2.TLC" in readme
    assert "run_tlc.sh" not in readme
    assert "run_tlc.sh" not in _read(MODEL_DIR / "VERDICT.txt")
