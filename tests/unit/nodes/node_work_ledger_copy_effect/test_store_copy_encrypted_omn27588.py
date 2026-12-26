# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily store copies encrypted in the stream to a declared public certificate (OMN-27588 AC11).

The real adapter and handler run their real shell pipelines and the real ``openssl`` against the stand-in
``kubectl`` and ``ssh`` of the store snapshot tests. The key pair is made here, in the test's own temporary
folder, and only the tests use its private half, to look at what was stored.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_copy_effect.adapters.adapters_store_snapshot import (
    KubeStoreDumps,
)
from omnimarket.nodes.node_work_ledger_copy_effect.handlers.handler_work_ledger_store_snapshot import (
    HandlerWorkLedgerStoreSnapshot,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import ModelDailyRequest
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_work_ledger_store_snapshot import (
    LAB_STORES,
    ModelStoreSnapshotResult,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError
from tests.unit.nodes.node_work_ledger_copy_effect.test_settings_and_key_store_snapshot import (
    RUN,
    SECRET,
    _Lab,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl"),
]

_ENCRYPTED = "store.dump.cms"
_PODS = {
    "settings_store": "settings-pg-0",
    "key_store_dev": "keys-dev-pg-0",
    "key_store_stability": "keys-stab-pg-0",
}


class _Keys:
    def __init__(self, folder: Path) -> None:
        folder.mkdir()
        self.certificate = folder / "recipient.pem"
        self.key = folder / "recipient.key"
        subprocess.run(
            [
                *("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes"),
                *("-subj", "/CN=test-recipient", "-days", "1"),
                *("-keyout", str(self.key), "-out", str(self.certificate)),
            ],
            check=True,
            capture_output=True,
        )

    def open(self, stored: Path) -> bytes:
        return subprocess.run(
            [
                *("openssl", "cms", "-decrypt", "-binary", "-inform", "DER"),
                *("-recip", str(self.certificate), "-inkey", str(self.key)),
                *("-in", str(stored)),
            ],
            check=True,
            capture_output=True,
        ).stdout


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Lab:
    return _Lab(tmp_path, monkeypatch)


@pytest.fixture
def keys(tmp_path: Path) -> _Keys:
    return _Keys(tmp_path / "keys")


def _run(lab: _Lab, **more: object) -> ModelStoreSnapshotResult:
    lab.state_file.write_text(json.dumps(lab.state))

    class Reporter:
        def report_stores(self, result: ModelStoreSnapshotResult) -> None:
            return None

    return HandlerWorkLedgerStoreSnapshot(
        dumps=KubeStoreDumps(lab.settings(**more)),
        reporter=Reporter(),
        min_free_bytes=1,
    ).handle(ModelDailyRequest(run_id=RUN, started_at=datetime.now(UTC)))


def _calls(lab: _Lab) -> list[list[str]]:
    if not lab.log.exists():
        return []
    return [json.loads(line) for line in lab.log.read_text().splitlines()]


def _stored_files(lab: _Lab) -> list[Path]:
    return [p for p in lab.directory.rglob("*") if p.is_file()]


def test_each_store_copy_is_stored_encrypted_and_no_open_dump_is_written(
    lab: _Lab, keys: _Keys
) -> None:
    result = _run(lab, recipient_certificate=str(keys.certificate))
    assert lab.outcomes(result) == dict.fromkeys(LAB_STORES, "store-verified")
    assert all(s.encrypted and "is encrypted" in s.detail for s in result.stores)
    for store, pod in _PODS.items():
        run_dir = lab.directory / store / RUN
        stored = run_dir / _ENCRYPTED
        assert not (run_dir / "store.dump").exists()
        assert stored.stat().st_mode & 0o077 == 0
        assert keys.open(stored) == f"dump of {pod}: {SECRET}".encode()
        manifest = json.loads((run_dir / "manifest.json").read_text())
        assert (
            manifest["dump_sha256"] == hashlib.sha256(stored.read_bytes()).hexdigest()
        )
        assert manifest["dump_bytes"] == stored.stat().st_size
        assert len(manifest["recipient_sha256"]) == 64
    for path in _stored_files(lab):
        assert SECRET.encode() not in path.read_bytes(), path.name


def test_the_restore_proof_comes_from_the_dump_stream_not_the_stored_file(
    lab: _Lab, keys: _Keys
) -> None:
    _run(lab, recipient_certificate=str(keys.certificate))
    calls = _calls(lab)
    assert sum("pg_restore" in " ".join(c) for c in calls) == len(LAB_STORES)
    assert sum(c[2] == "delete" for c in calls) == len(LAB_STORES)
    assert _ENCRYPTED not in lab.log.read_text()
    dumps = KubeStoreDumps(lab.settings(recipient_certificate=str(keys.certificate)))
    with pytest.raises(CopyStepError, match="never restored from storage"):
        dumps.restore("settings_store", RUN)


def test_a_restore_that_fails_or_differs_leaves_the_copy_unverified(
    lab: _Lab, keys: _Keys
) -> None:
    drill = "store-drill-{}-" + RUN.lower()
    lab.state["restore_fails"] = [drill.format("settings-store")]
    lab.state["restored"] = {drill.format("key-store-dev"): {"public.a": 2}}
    result = _run(lab, recipient_certificate=str(keys.certificate))
    assert lab.outcomes(result) == {
        "settings_store": "store-restore-failed",
        "key_store_dev": "store-restore-mismatch",
        "key_store_stability": "store-verified",
    }
    assert result.alert
    assert SECRET not in lab.said(result)
    for store in ("settings_store", "key_store_dev"):
        assert not (lab.directory / store / RUN / "VERIFIED").exists()
    assert sum(c[2] == "delete" for c in _calls(lab)) == len(LAB_STORES)


def test_a_failed_dump_is_named_as_the_dump(lab: _Lab, keys: _Keys) -> None:
    lab.state["down"] = ["keys-dev-pg-0"]
    result = _run(lab, recipient_certificate=str(keys.certificate))
    assert lab.outcomes(result)["key_store_dev"] == "store-dump-failed"
    assert lab.outcomes(result)["key_store_stability"] == "store-verified"
    assert not (lab.directory / "key_store_dev" / RUN / "VERIFIED").exists()
    assert SECRET not in lab.said(result)


@pytest.mark.parametrize("content", [None, "not a certificate\n"])
def test_a_declared_certificate_that_cannot_be_read_fails_each_store_by_name(
    lab: _Lab, tmp_path: Path, content: str | None
) -> None:
    certificate = tmp_path / "recipient.pem"
    if content is not None:
        certificate.write_text(content)
    result = _run(lab, recipient_certificate=str(certificate))
    assert lab.outcomes(result) == dict.fromkeys(
        LAB_STORES, "store-recipient-unreadable"
    )
    assert result.alert
    assert not _stored_files(lab)
    assert not [c for c in _calls(lab) if c[2] in ("run", "exec")]


def test_with_no_certificate_the_copy_is_as_before_and_says_so(lab: _Lab) -> None:
    result = _run(lab)
    assert lab.outcomes(result) == dict.fromkeys(LAB_STORES, "store-verified")
    assert all(not s.encrypted and "not encrypted" in s.detail for s in result.stores)
    for store in LAB_STORES:
        run_dir = lab.directory / store / RUN
        assert (run_dir / "store.dump").read_text().startswith("dump of ")
        assert not (run_dir / _ENCRYPTED).exists()
        assert "recipient_sha256" not in json.loads(
            (run_dir / "manifest.json").read_text()
        )
    assert "recipient_certificate" not in lab.settings().model_dump()


def test_a_certificate_path_that_is_not_absolute_is_refused(lab: _Lab) -> None:
    with pytest.raises(ValueError, match="recipient_certificate"):
        lab.settings(recipient_certificate="recipient.pem")


def _workflow_store(tmp_path: Path) -> dict[str, str]:
    path = tmp_path / "server.db"
    con = sqlite3.connect(path)
    con.execute("pragma journal_mode=wal")
    con.execute("create table executions (id integer primary key, body text)")
    con.executemany("insert into executions (body) values (?)", [(SECRET,)] * 5)
    con.commit()
    con.close()
    return {"namespace": "workflows", "pod": "server-0", "path": str(path)}


def test_the_workflow_database_copy_is_encrypted_and_proven_from_the_stream(
    lab: _Lab, keys: _Keys, tmp_path: Path
) -> None:
    result = _run(
        lab,
        recipient_certificate=str(keys.certificate),
        temporal_store=_workflow_store(tmp_path),
    )
    assert lab.outcomes(result)["temporal_store"] == "store-verified"
    run_dir = lab.directory / "temporal_store" / RUN
    assert [p.name for p in run_dir.glob("*.dump*")] == [_ENCRYPTED]
    assert SECRET.encode() not in (run_dir / _ENCRYPTED).read_bytes()
    opened = tmp_path / "opened.db"
    opened.write_bytes(keys.open(run_dir / _ENCRYPTED))
    held = sqlite3.connect(opened)
    assert held.execute("select count(*) from executions").fetchone() == (5,)
    held.close()
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert manifest["tables"] == [{"table": "executions", "row_count": 5}]
    # the program inside the pod holds its copy in memory, never in a file
    (program,) = [c for c in _calls(lab) if c[2] == "exec" and "python3" in c]
    assert "tempfile" not in " ".join(program)


def test_an_encrypted_workflow_copy_cut_short_is_not_verified(
    lab: _Lab, keys: _Keys, tmp_path: Path
) -> None:
    lab.state["cut_at"] = 4096
    result = _run(
        lab,
        recipient_certificate=str(keys.certificate),
        temporal_store=_workflow_store(tmp_path),
    )
    assert lab.outcomes(result)["temporal_store"] == "store-transfer-mismatch"
    assert not (lab.directory / "temporal_store" / RUN / "VERIFIED").exists()
