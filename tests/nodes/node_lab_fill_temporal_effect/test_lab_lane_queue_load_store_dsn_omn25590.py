# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25590: a queue load on a host without the fill's env file reads the store DSN from the host's declared 0600 env file."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_floor_fill_orchestrator.container import container_live
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

_NAME = "EXAMPLE_FLOOR_FILL_DSN"
# A marker, not a connection string: the store is a fake that records what it was handed.
_MARKER = "synthetic-store-marker"


@pytest.fixture
def store() -> InMemoryFloorStateStore:
    return InMemoryFloorStateStore()


@pytest.fixture
def handed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: InMemoryFloorStateStore
) -> list[str]:
    """A host whose overlay names a fill env file it does not hold; answers the DSNs the store was built with."""
    section = {
        "store_dsn_env": _NAME,
        "store_dsn_env_file": str(tmp_path / "absent" / "fill.env"),
        "store_schema_name": "public",
        "store_table_name": "floor_fill_state",
        "store_connect_timeout_seconds": 5,
        "floor_fetch_timeout_seconds": 5.0,
        "plan_file_pattern": "{line_id}.md",
        "ledger_path": str(tmp_path / "ledger.md"),
        "process_output_dir": str(tmp_path / "out"),
        "pool_snapshot_path": str(tmp_path / "pool.json"),
        "pool_record_suffix": ".read-at.json",
        "pool_snapshot_max_age_seconds": 180,
        "pool_engine": "claude_sonnet",
        "mint_timeout_seconds": 5.0,
        "andon_state_dir": str(tmp_path / "andon"),
    }
    overlay = tmp_path / "roots" / "node_floor_fill_orchestrator" / "overlay.yaml"
    overlay.parent.mkdir(parents=True)
    overlay.write_text(
        yaml.safe_dump({"floor_fill_live": section, "lab_hosts": []}), encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    seen: list[str] = []

    def build(_settings: object, *, dsn: str) -> InMemoryFloorStateStore:
        seen.append(dsn)
        return store

    monkeypatch.setattr(container_live, "build_live_store", build)
    return seen


def _host_env_file(tmp_path: Path, mode: int) -> None:
    path = tmp_path / "home" / ".omnibase" / ".env"
    path.parent.mkdir(parents=True)
    path.write_text(f"OTHER=1\n{_NAME}={_MARKER}\n", encoding="utf-8")
    path.chmod(mode)


def _load(tmp_path: Path) -> int:
    source = tmp_path / "queue.tsv"
    brief = "fix it\\nRead at: 2026-12-16T03:00:00Z\\nkind: analysis"
    source.write_text(
        "\t".join(("q-dsn", "OMN-9", "omnimarket", "lab", "-", brief, "")) + "\n",
        encoding="utf-8",
    )
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    fill.add_arguments(sub.add_parser("queue-load"), "queue-load")
    args = parser.parse_args(
        ["queue-load", "--file", str(source), "--registry-root", str(tmp_path)]
    )
    return fill.run_verb(args, environ={})


def test_the_load_stores_the_line_with_the_dsn_of_the_host_env_file(
    tmp_path: Path,
    handed: list[str],
    store: InMemoryFloorStateStore,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _host_env_file(tmp_path, 0o600)
    assert _load(tmp_path) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["stored"] == 1
    assert handed == [_MARKER]
    assert _MARKER not in captured.out + captured.err
    queue = HandlerFloorFillWorkQueue(
        store=store,
        now=lambda: datetime.now(UTC),
        lease_ttl_seconds=600,
    )
    assert queue.pending() == ("q-dsn",)


def test_a_host_env_file_that_others_can_read_is_not_read(
    tmp_path: Path, handed: list[str]
) -> None:
    _host_env_file(tmp_path, 0o644)
    with pytest.raises(ValueError, match=f"store-dsn-unset:{_NAME}"):
        _load(tmp_path)
    assert handed == []
