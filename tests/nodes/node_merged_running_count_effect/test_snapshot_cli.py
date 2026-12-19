# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The count and its per-merge detail must see the same source readings in a tick."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from omnimarket.models.host_table import ModelHostTableResult
from omnimarket.models.model_merged_running_count import (
    ModelMergedRunningSnapshot,
    ModelMrcEvidence,
    ModelMrcEvidenceRead,
)
from omnimarket.nodes.node_merged_running_count_effect import (
    runtime_merged_running_count as runtime,
)
from omnimarket.nodes.node_merged_running_count_effect.models.model_merged_running_count_run import (
    ModelMergedRunningCountRunResult,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.rows_read import (
    LedgerRowsUnreadableError,
)

NOW = datetime(2026, 11, 1, 23, tzinfo=UTC)
ARGS = ["--now", NOW.isoformat()]


@pytest.fixture
def sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Mock, Mock, Mock, Mock]:
    """Every input is local to this test. The real runtime binds the count handler."""
    watcher = tmp_path / "watcher.json"
    watcher.write_text(
        json.dumps(
            {
                "merges": {
                    "omnimarket#7": {
                        "repo": "omnimarket",
                        "number": 7,
                        "base": "dev",
                        "merge_sha": "abcd12345678",
                        "merged_at": "2026-11-01T21:30:00Z",
                    }
                },
                "prs": {},
            }
        )
    )
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_PR_WATCHER_STATE", str(watcher))
    original = Path.read_text
    watch = Mock(wraps=watcher.read_text)

    def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == watcher:
            return str(watch(*args, **kwargs))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    ledger = Mock(
        return_value=(
            "2026-11-01T21:31:00Z | STATUS | lane=adopt-merged | ADOPTED pr=omnibase_core#8 merge=abcd12345678",
            "2026-11-01T22:00:00Z | CLAIM | lane=example | host=h1",
        )
    )
    lab = Mock()
    lab.read.return_value = ModelMrcEvidenceRead()
    provenance = Mock()
    provenance.read.return_value = ModelMrcEvidenceRead(
        evidence=(
            ModelMrcEvidence(
                repo="omnimarket",
                number=7,
                kind="deployed",
                source="fixture",
                observed_at=NOW,
            ),
        )
    )
    monkeypatch.setattr(runtime, "read_window_rows", ledger)
    monkeypatch.setattr(runtime, "build_lab_pass_source", lambda *_: (lab, ""))
    monkeypatch.setattr(runtime, "build_provenance_source", lambda *_: (provenance, ""))
    monkeypatch.setattr(
        runtime,
        "read_host_table",
        lambda: ModelHostTableResult(rows=(), admitted=(), excluded=()),
    )
    return ledger, watch, lab.read, provenance.read


def test_cli_reads_once_per_invocation_and_preserves_default_schema(
    sources: tuple[Mock, Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert runtime.main(ARGS) == 0
    result = ModelMergedRunningCountRunResult.model_validate_json(
        capsys.readouterr().out
    )
    assert result.evidence_records_read == 2
    assert result.count.lanes_on_unlisted_hosts == ("example",)
    for read in sources:
        read.assert_called_once()

    assert runtime.main([*ARGS, "--snapshot"]) == 0
    snapshot = ModelMergedRunningSnapshot.model_validate_json(capsys.readouterr().out)
    assert snapshot.count == result.count
    assert [e.kind for e in snapshot.evidence.evidence] == ["adopted", "deployed"]
    assert snapshot.evidence.unread_cause == ""
    assert sum(day.running for day in snapshot.count.days) == 1
    assert all(read.call_count == 2 for read in sources)


def test_partial_snapshot_keeps_the_failure_until_the_next_call(
    sources: tuple[Mock, Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
) -> None:
    provenance = sources[-1]
    provenance.side_effect = [
        ModelMrcEvidenceRead(unread_cause="unreachable"),
        provenance.return_value,
    ]
    assert runtime.main([*ARGS, "--snapshot"]) == 0
    first = ModelMergedRunningSnapshot.model_validate_json(capsys.readouterr().out)
    assert first.count.evidence_unread == ("deployed: unreachable",)
    assert first.evidence.unread_cause == "unreachable"
    assert [e.kind for e in first.evidence.evidence] == ["adopted"]
    provenance.assert_called_once()

    assert runtime.main([*ARGS, "--snapshot"]) == 0
    second = ModelMergedRunningSnapshot.model_validate_json(capsys.readouterr().out)
    assert not second.count.evidence_unread
    assert not second.evidence.unread_cause
    assert sum(day.running for day in second.count.days) == 1


@pytest.mark.parametrize("flags", [[], ["--snapshot"]])
def test_unread_ledger_refuses_without_emitting_a_partial_result(
    flags: list[str],
    sources: tuple[Mock, Mock, Mock, Mock],
    capsys: pytest.CaptureFixture[str],
) -> None:
    sources[0].side_effect = LedgerRowsUnreadableError("fixture refused")
    with pytest.raises(SystemExit, match="REFUSED merged-running-count"):
        runtime.main([*ARGS, *flags])
    assert not capsys.readouterr().out
    sources[0].assert_called_once()
