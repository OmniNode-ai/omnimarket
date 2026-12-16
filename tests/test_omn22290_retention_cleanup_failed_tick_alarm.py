# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A retention cleanup run that ends in error is an alarm (OMN-22290).

Exemplar: ``tests/nodes/test_omn17427_file_retention.py`` (same node, same file entries). The recorded failure: the
``onex-retention-cleanup`` unit of a pool host exited 1 with every archive entry ``archive_unavailable`` (no archive root) and nothing
reached the failure topic.
"""

from __future__ import annotations

import datetime as dt
import os
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from omnimarket.nodes.node_retention_cleanup import __main__ as cli
from omnimarket.nodes.node_retention_cleanup.handlers import (
    handler_retention_cleanup as handler_module,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_cleanup import (
    NodeRetentionCleanup,
    RetentionCleanupRequest,
    RetentionCleanupResult,
    raise_alarm,
    terminal_event_topic,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionEntry,
)

pytestmark = pytest.mark.unit


class _Publisher:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, Mapping[str, object]]] = []

    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool:
        self.sent.append((topic, event_type, payload))
        return True


def _entries(root: Path, action: str) -> tuple[FileRetentionEntry, ...]:
    return (
        FileRetentionEntry(
            name="reports", path=str(root), keep_days=7, action=action, enabled=True
        ),
    )


def _run(
    root: Path, action: str, archive_root: str
) -> tuple[RetentionCleanupResult, int]:
    old = root / "old.txt"
    old.write_text("x")
    long_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=60)).timestamp()
    os.utime(old, (long_ago, long_ago))
    result = NodeRetentionCleanup().handle(
        RetentionCleanupRequest(
            include_files=True,
            file_entries=_entries(root, action),
            file_archive_root=archive_root,
        )
    )
    return result, 0


def test_an_archive_entry_with_no_archive_root_raises_the_alarm_naming_the_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "reports"
    root.mkdir()
    result, _ = _run(root, "archive", "")
    assert result.status.value == "error"
    publisher = _Publisher()
    raise_alarm(result, publisher)
    topic, event_type, payload = publisher.sent[0]
    assert (
        topic
        == terminal_event_topic()
        == "onex.evt.omnimarket.retention-cleanup-completed.v1"
    )
    assert event_type == "retention_cleanup_failed"
    assert payload["status"] == "error"
    assert payload["failed_entries"] == [
        {"name": "reports", "status": "archive_unavailable"}
    ]
    assert "reports=archive_unavailable" in capsys.readouterr().err


def test_a_clean_run_raises_no_alarm_and_exits_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Positive control: a delete entry needs no archive root, so the run is not an error and sends nothing."""
    root = tmp_path / "reports"
    root.mkdir()
    result, _ = _run(root, "delete", "")
    assert result.status.value != "error"
    publisher = _Publisher()
    monkeypatch.setattr(sys, "argv", ["prog"])
    monkeypatch.setattr(NodeRetentionCleanup, "handle", lambda _self, _request: result)
    monkeypatch.setattr(
        handler_module, "DeclaredBrokerPublisher", lambda _node: publisher
    )
    cli.main()
    assert publisher.sent == []


def test_main_exits_1_and_raises_the_alarm_on_an_errored_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "reports"
    root.mkdir()
    result, _ = _run(root, "archive", "")
    publisher = _Publisher()
    monkeypatch.setattr(sys, "argv", ["prog"])
    monkeypatch.setattr(NodeRetentionCleanup, "handle", lambda _self, _request: result)
    monkeypatch.setattr(
        handler_module, "DeclaredBrokerPublisher", lambda _node: publisher
    )
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert exited.value.code == 1
    assert len(publisher.sent) == 1
