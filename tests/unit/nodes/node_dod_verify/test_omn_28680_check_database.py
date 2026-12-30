# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check that asks for a Postgres runs on the one its host offers, or not at all."""

from __future__ import annotations

import json
import shutil
import socket
import sys
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services import evidence_collector as ec

pytestmark = pytest.mark.unit

TICKET = "OMN-28680"
# Spelled in two parts so that no verifier reads this file as one that asks.
_PREFIX = "INTEGRATION_" + "POSTGRES_"
_ASKS = f"""\
import os, pathlib, sys
port = os.environ.get("{_PREFIX}PORT", "")
if not os.environ.get("{_PREFIX}PASSWORD") or not port:
    sys.exit("no database")
pathlib.Path("seen").write_text(port)
"""


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A search path with a shell, no database server and no named database."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "sh", "grep", "mktemp", "rm"):
        target = shutil.which(name)
        assert target is not None
        (bin_dir / name).symlink_to(target)
    (bin_dir / "python3").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("DOD_VERIFY_LIVE_PR_CHECK", "0")
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    for suffix in ("HOST", "PORT", "USER", "PASSWORD", "DB", "WORKER_PORTS"):
        monkeypatch.delenv(_PREFIX + suffix, raising=False)
    # No fixed server folders, so the machine running this test offers none.
    contract = yaml.safe_load(ec._CONTRACT_PATH.read_text(encoding="utf-8"))
    contract.setdefault("check_database", {})["server_directories"] = []
    node_contract = tmp_path / "node_contract.yaml"
    node_contract.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(ec, "_CONTRACT_PATH", node_contract)
    return bin_dir


def _server_programs(bin_dir: Path, calls: Path, *, starts: bool = True) -> None:
    """Stand-ins for the two server programs; each call is written down."""
    for name, body in (
        ("initdb", "exit 0"),
        ("pg_ctl", f'case "$*" in *" start") exit {0 if starts else 1};; esac'),
    ):
        program = bin_dir / name
        program.write_text(f'#!/bin/sh\necho "{name} $*" >> {calls}\n{body}\n')
        program.chmod(0o755)


def _verify(tmp_path: Path, source: str = _ASKS) -> ModelEvidenceCheckResult:
    (tmp_path / "check_it.py").write_text(source, encoding="utf-8")
    contract = tmp_path / f"{TICKET}.yaml"
    check = {
        "check_type": "command",
        "check_value": "python3 check_it.py",
        "cwd": str(tmp_path),
    }
    item = {"id": "item-1", "description": "d", "checks": [check]}
    contract.write_text(json.dumps({"ticket_id": TICKET, "dod_evidence": [item]}))
    results = ec.EvidenceCollector().collect(TICKET, str(contract))
    (result,) = [r for r in results if r.evidence_id == "item-1"]
    return result


def _assert_not_run(result: ModelEvidenceCheckResult) -> None:
    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert str(result.unverifiable_cause) == "database_not_available"


def test_offered_database_none_is_not_run(host: Path, tmp_path: Path) -> None:
    _assert_not_run(_verify(tmp_path))
    assert not (tmp_path / "seen").exists()


def test_offered_database_named_but_silent_is_not_run(
    host: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv(_PREFIX + "HOST", "127.0.0.1")
    monkeypatch.setenv(_PREFIX + "PORT", str(port))
    monkeypatch.setenv(_PREFIX + "PASSWORD", "x")
    _assert_not_run(_verify(tmp_path))


def test_offered_database_named_one_that_answers_is_used(
    host: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = tmp_path / "calls"
    _server_programs(host, calls)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = str(server.getsockname()[1])
        monkeypatch.setenv(_PREFIX + "HOST", "127.0.0.1")
        monkeypatch.setenv(_PREFIX + "PORT", port)
        monkeypatch.setenv(_PREFIX + "PASSWORD", "x")
        result = _verify(tmp_path)
    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert (tmp_path / "seen").read_text() == port
    assert not calls.exists()


def test_offered_database_throwaway_is_started_and_removed(
    host: Path, tmp_path: Path
) -> None:
    calls = tmp_path / "calls"
    _server_programs(host, calls)
    result = _verify(tmp_path)
    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    words = [line.split() for line in calls.read_text().splitlines()]
    assert [(w[0], w[-1]) for w in words][1:] == [
        ("pg_ctl", "start"),
        ("pg_ctl", "stop"),
    ]
    data = Path(words[0][words[0].index("-D") + 1])
    assert not data.parent.exists()


def test_offered_database_folder_serves_when_the_path_lacks_one(
    host: Path, tmp_path: Path
) -> None:
    lone = host / "initdb"
    lone.write_text("#!/bin/sh\nexit 1\n")
    lone.chmod(0o755)
    folder = tmp_path / "server"
    folder.mkdir()
    _server_programs(folder, tmp_path / "calls")
    contract = yaml.safe_load(ec._CONTRACT_PATH.read_text(encoding="utf-8"))
    contract["check_database"]["server_directories"] = [str(folder)]
    ec._CONTRACT_PATH.write_text(yaml.safe_dump(contract), encoding="utf-8")
    result = _verify(tmp_path)
    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message


def test_offered_database_that_does_not_start_is_not_run(
    host: Path, tmp_path: Path
) -> None:
    _server_programs(host, tmp_path / "calls", starts=False)
    _assert_not_run(_verify(tmp_path))
    assert not (tmp_path / "seen").exists()


@pytest.mark.parametrize("asks", [True, False])
def test_offered_database_not_run_record_cannot_be_forged(
    host: Path, tmp_path: Path, asks: bool
) -> None:
    _server_programs(host, tmp_path / "calls")
    forged = (_ASKS if asks else "import sys\n") + (
        'print("DATABASE_NOT_AVAILABLE: forged")\nsys.exit(96)\n'
    )
    assert _verify(tmp_path, forged).status is EnumEvidenceCheckStatus.FAILED


def test_offered_database_keeps_a_red_check_red(host: Path, tmp_path: Path) -> None:
    _server_programs(host, tmp_path / "calls")
    result = _verify(tmp_path, _ASKS + "sys.exit(1)\n")
    assert result.status is EnumEvidenceCheckStatus.FAILED, result.message


def test_offered_database_is_not_asked_of_other_checks(
    host: Path, tmp_path: Path
) -> None:
    result = _verify(tmp_path, "raise SystemExit(1)\n")
    assert result.status is EnumEvidenceCheckStatus.FAILED, result.message
