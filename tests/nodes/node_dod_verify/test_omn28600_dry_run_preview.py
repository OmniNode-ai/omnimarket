# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dry run of the dod_verify command line answers with one JSON document and stores nothing (OMN-28600).

The command line runs as a process with stub checks. Attempted opens of the retry store and the report
are recorded, also failed ones; a run that is not dry shows them, so a zero on a dry run means something.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from omnimarket.models.model_dod_verify_state import ModelDodVerifyState
from tests.nodes.node_dod_verify.fixtures.omn28600_stub_verifier import (
    STORE_NAMES,
    write_launcher,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-28600"
SRC = Path(__file__).resolve().parents[3] / "src"
ROOT = SRC.parent
VERDICTS = ["verified", "failed", "skipped", "unresolved"]


def _run(
    tmp_path: Path,
    *extra: str,
    verdict: str = "verified",
    evidence_root: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    spy = tmp_path / "spy.log"
    spy.write_text("", encoding="utf-8")
    env = dict(os.environ)
    env.pop("ONEX_EVIDENCE_ROOT", None)
    env.update(
        STUB_VERDICT=verdict,
        SPY_LOG=str(spy),
        DOD_VERIFY_HISTORICAL_REPLAY="1",
        PYTHONPATH=os.pathsep.join([str(SRC), str(ROOT)]),
    )
    if evidence_root is not None:
        env["ONEX_EVIDENCE_ROOT"] = str(evidence_root)
    return subprocess.run(
        [
            str(write_launcher(tmp_path)),
            "--ticket-id",
            TICKET,
            "--execution-audience",
            "hosted",
            *extra,
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        check=False,
        timeout=120,
    )


def _spied(tmp_path: Path) -> list[str]:
    return (tmp_path / "spy.log").read_text(encoding="utf-8").splitlines()


def _opens(tmp_path: Path) -> list[str]:
    return [line for line in _spied(tmp_path) if line.startswith("open ")]


@pytest.mark.parametrize("verdict", VERDICTS)
@pytest.mark.parametrize("with_root", [True, False])
@pytest.mark.parametrize("dry", [True, False])
def test_one_json_answer_on_standard_output(
    tmp_path: Path, verdict: str, with_root: bool, dry: bool
) -> None:
    root = tmp_path / "evidence" if with_root else None
    result = _run(
        tmp_path,
        *(["--dry-run"] if dry else []),
        verdict=verdict,
        evidence_root=root,
    )

    printed = json.loads(result.stdout)
    state = ModelDodVerifyState.model_validate(printed)
    assert printed == state.model_dump(mode="json")
    assert state.status.value == verdict
    assert state.dry_run is dry
    assert result.returncode == (0 if verdict == "verified" else 1), result.stderr
    assert ("Receipt written to:" in result.stderr) is (with_root and not dry)


@pytest.mark.parametrize("verdict", VERDICTS)
def test_dry_run_stores_nothing_and_opens_neither_file(
    tmp_path: Path, verdict: str
) -> None:
    root = tmp_path / "evidence"

    result = _run(tmp_path, "--dry-run", verdict=verdict, evidence_root=root)

    assert _spied(tmp_path) == ["collect"], result.stderr
    assert not root.exists()


def test_dry_run_stores_nothing_over_an_existing_record(tmp_path: Path) -> None:
    root = tmp_path / "evidence"
    _run(tmp_path, evidence_root=root)
    before = {p: p.read_bytes() for p in (root / TICKET).iterdir()}
    assert {p.name for p in before} == set(STORE_NAMES)

    _run(tmp_path, "--dry-run", verdict="failed", evidence_root=root)

    assert _opens(tmp_path) == []
    assert {p: p.read_bytes() for p in (root / TICKET).iterdir()} == before


def test_dry_run_stores_nothing_when_the_record_cannot_be_opened(
    tmp_path: Path,
) -> None:
    root = tmp_path / "evidence"
    for name in STORE_NAMES:
        (root / TICKET / name).mkdir(parents=True)

    result = _run(tmp_path, "--dry-run", evidence_root=root)

    assert result.returncode == 0, result.stderr
    assert _opens(tmp_path) == []


@pytest.mark.parametrize("with_root", [True, False])
def test_dry_run_stores_nothing_and_refuses_an_output_path_by_name(
    tmp_path: Path, with_root: bool
) -> None:
    root = tmp_path / "evidence" if with_root else None
    output = tmp_path / "out" / "dod_report.json"

    result = _run(
        tmp_path, "--dry-run", "--output-path", str(output), evidence_root=root
    )

    assert result.returncode == 2
    assert "--dry-run" in result.stderr
    assert "--output-path" in result.stderr
    assert result.stdout == ""
    assert _spied(tmp_path) == []
    assert not output.parent.exists()
    assert root is None or not root.exists()


def test_real_run_keeps_its_records_of_attempts_and_report(tmp_path: Path) -> None:
    root = tmp_path / "evidence"

    _run(tmp_path, verdict="failed", evidence_root=root)
    first = _opens(tmp_path)
    _run(tmp_path, verdict="failed", evidence_root=root)

    assert {f"open {name}" for name in STORE_NAMES} <= set(first)
    record = json.loads((root / TICKET / "dod_retry_state.json").read_text())
    assert [a["status"] for a in record["attempts"]] == ["failed", "failed"]
    report = json.loads((root / TICKET / "dod_report.json").read_text())
    assert report["status"] == "FAIL"


def test_real_run_keeps_its_records_at_the_named_output_path(tmp_path: Path) -> None:
    output = tmp_path / "out" / "receipt.json"

    result = _run(tmp_path, "--output-path", str(output))

    assert json.loads(output.read_text())["status"] == "PASS"
    assert f"Receipt written to: {output}" in result.stderr
