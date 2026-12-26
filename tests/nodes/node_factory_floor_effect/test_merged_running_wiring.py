# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The floor effect fills floor.merged_running from the count reader it is given, and names the cause when it cannot."""

from __future__ import annotations

import json
import shlex
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_merged_running_count import (
    ModelMergedRunningCountRequest,
    ModelMergedRunningCountResult,
)
from omnimarket.nodes.node_factory_floor_compute.models.model_factory_floor_output import (
    ModelFloorSection,
)
from omnimarket.nodes.node_factory_floor_effect.handlers.handler_factory_floor_effect import (
    HandlerFactoryFloorEffect,
)
from omnimarket.nodes.node_factory_floor_effect.models.model_factory_floor_run import (
    ModelFactoryFloorRunRequest,
)
from omnimarket.nodes.node_factory_floor_effect.source_loader import load_contract
from omnimarket.nodes.node_merged_running_count_compute.handlers.handler_merged_running_count import (
    HandlerMergedRunningCount,
)
from omnimarket.nodes.node_merged_running_count_effect.sources.source_contract_config import (
    load_contract_config,
)
from tests.nodes.node_factory_floor_effect.test_runtime_factory_floor import (
    CONTRACT,
    _argv,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 10, 31, 12, 0, 0, tzinfo=UTC)


class _Reader:
    def read(self, now: datetime) -> ModelMergedRunningCountResult:
        return HandlerMergedRunningCount().handle(
            ModelMergedRunningCountRequest(
                now=now, config=load_contract_config(), prs=(), hosts=()
            )
        )


class _Broken:
    def read(self, now: datetime) -> ModelMergedRunningCountResult:
        raise OSError("the PR watcher state is gone")


_READER_OVERLAY = {
    "moved_readers": ["merged-running-count"],
    "max_watermark_age_seconds": 900,
    "page_size": 200,
    "max_pages": 50,
    "rows_lines_only": False,
    "route": {
        "kind": "command",
        "command_env": "ONEX_LEDGER_BUS_READ_COMMAND",
        "timeout_seconds": 30,
    },
    "parity": {"receipt_lane": "work-ledger-parity", "window_hours": 48},
    "events": {"journal_env": "ONEX_LEDGER_READER_JOURNAL"},
}

# The bus read command a host binds: one request on stdin, one fresh ``ok`` rows answer (no rows) on stdout.
_READ_COMMAND = (
    "import json, sys; from datetime import UTC, datetime; "
    "request = json.load(sys.stdin); "
    "stamp = datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'); "
    "print(json.dumps({'correlation_id': request['correlation_id'], 'status': 'ok', "
    "'lines': [], 'matched': 0, 'freshness': {'newest_projected_at': stamp}, 'watermark': stamp}))"
)


def _record(world: dict[str, Path], reader: Any) -> dict[str, Any]:
    handler = HandlerFactoryFloorEffect(merged_running=reader)
    request = ModelFactoryFloorRunRequest(
        plan_path_contains=("beta/plans/2026-10-",),
        now=NOW,
        ledger_rows_file=str(world["ledger"]),
        home=str(world["home"]),
        kb=str(world["kb"]),
    )
    result = handler.handle(request)
    document: dict[str, Any] = json.loads(Path(result.output_path).read_text())
    assert (
        Path(result.output_path)
        == world["home"] / load_contract(CONTRACT).runtime.output.relpath
    )
    return document


def test_merged_running_is_an_additive_optional_field_of_the_floor_section() -> None:
    field = ModelFloorSection.model_fields["merged_running"]
    assert field.is_required() is False
    assert field.default is None


def test_merged_running_is_filled_from_the_count_reader(
    world: dict[str, Path],
) -> None:
    document = _record(world, _Reader())
    section = document["floor"]["merged_running"]
    assert section["schema_id"] == "omnimarket.merged_running_count.v1"
    assert section["generated_at"].startswith("2026-10-31T12:00:00")
    assert document["sources"]["merged_running_cause"] == ""


def test_merged_running_is_null_with_a_named_cause_when_no_reader_is_bound(
    world: dict[str, Path],
) -> None:
    document = _record(world, None)
    assert document["floor"]["merged_running"] is None
    assert (
        document["sources"]["merged_running_cause"]
        == "no merged-running count reader is bound"
    )


def test_merged_running_reader_failure_leaves_the_floor_written_and_names_the_cause(
    world: dict[str, Path],
) -> None:
    document = _record(world, _Broken())
    assert document["floor"]["merged_running"] is None
    assert "the PR watcher state is gone" in document["sources"]["merged_running_cause"]
    assert document["lines"]


def test_merged_running_cli_binds_the_count_reader(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_factory_floor_effect import (
        runtime_factory_floor as runtime,
    )

    bound: list[object] = []

    def bind() -> _Reader:
        bound.append(1)
        return _Reader()

    monkeypatch.setattr(runtime, "bind_merged_running_reader", bind)
    assert runtime.main(_argv(world, "--plan", "beta/plans/2026-10-")) == 0
    assert bound == [1]
    document = json.loads(
        (world["home"] / load_contract(CONTRACT).runtime.output.relpath).read_text()
    )
    assert document["floor"]["merged_running"] is not None


def test_merged_running_reader_reads_the_host_table_from_env(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merged-running reader resolves the host table from the environment."""
    monkeypatch.delenv("ONEX_LAB_RUN_HOSTS", raising=False)
    overlay = world["home"] / "floor-overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "plan_path_contains": ["beta/plans/2026-10-"],
                "processes": [],
                "roles": [],
                "release_required_repos": [],
                "held_gates": [],
                "host_table_relpath": "hosts.yaml",
            }
        )
    )
    monkeypatch.setenv("ONEX_FACTORY_FLOOR_OVERLAY", str(overlay))
    (world["home"] / "hosts.yaml").write_text(
        "hosts: [{name: h051, target: h051.lan, cap: 2}]\n"
    )
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(world["home"] / "hosts.yaml"))
    document = _record(world, _Reader())
    assert document["floor"]["merged_running"] is not None


def test_merged_running_real_reader_uses_the_resolved_table_without_the_env(
    world: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_merged_running_count_effect.runtime_merged_running_count import (
        MergedRunningCountReader,
    )

    home = world["home"]
    monkeypatch.setenv("OMNI_HOME", str(home))
    monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(home / "hosts.yaml"))
    monkeypatch.delenv("ONEX_PR_WATCHER_STATE", raising=False)
    ledger = home / "ledger.md"
    ledger.write_text("")
    monkeypatch.setenv("ONEX_LEDGER_PATH", str(ledger))
    overlay = home / "floor-overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "plan_path_contains": ["beta/plans/2026-10-"],
                "processes": [],
                "roles": [],
                "release_required_repos": [],
                "held_gates": [],
                "host_table_relpath": "hosts.yaml",
            }
        )
    )
    monkeypatch.setenv("ONEX_FACTORY_FLOOR_OVERLAY", str(overlay))
    # The count reader reads the ledger window through the moved ledger reader, which needs its own overlay
    # (found under the overlay root the world names) and the bus read command that overlay's route names.
    reader_overlay = (
        world["home"].parent / "overlays/node_work_ledger_reader_effect/overlay.yaml"
    )
    reader_overlay.parent.mkdir(parents=True, exist_ok=True)
    reader_overlay.write_text(yaml.safe_dump(_READER_OVERLAY), encoding="utf-8")
    monkeypatch.setenv(
        "ONEX_LEDGER_BUS_READ_COMMAND",
        shlex.join([sys.executable, "-c", _READ_COMMAND]),
    )
    (home / "hosts.yaml").write_text(
        "hosts: [{name: h051, target: h051.lan, cap: 2}]\n"
    )
    (home / ".claude_scratch/pr-watcher/state.json").write_text(
        json.dumps(
            {
                "last_tick": NOW.isoformat(),
                "merges": {
                    "omnimarket#1": {
                        "repo": "omnimarket",
                        "number": 1,
                        "base": "dev",
                        "merge_sha": "a" * 40,
                        "merged_at": NOW.isoformat(),
                    }
                },
                "prs": {},
            }
        )
    )

    document = _record(world, MergedRunningCountReader())
    count = document["floor"]["merged_running"]
    assert count is not None, document["sources"]["merged_running_cause"]
    assert (count["days"][0]["merged"], count["days"][0]["running"]) == (1, 0)
    assert count["idle_hosts"][0] == {
        "host": "h051",
        "state": "read",
        "slots": 2,
        "live_slots": 0,
        "idle": 2,
        "slots_source": "table_cap",
        "cause": "no placement advertisement for the host",
    }
    assert document["sources"]["merged_running_cause"] == ""
