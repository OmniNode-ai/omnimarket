# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A second snapshot instance reads the overlay file its unit pins (OMN-23514).

The cutover repositories' unit sets ONEX_LANDING_SNAPSHOT_OVERLAY_FILE; the pinned file wins over the
node's overlay under ONEX_SKILL_OVERLAY_ROOTS, and a broken pinned file refuses naming the pin, never
falling back to the controller's overlay. A declared settings store is asked for the pinned instance
under its own name (OMN-28101), so the record of the unpinned instance never replaces the pinned file.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect import runtime_snapshot
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_snapshot_overlay_load import (
    HandlerSnapshotOverlayLoad,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
    InMemoryLandingSnapshotPublisher,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay import (
    OVERLAY_FILE_ENV,
    OVERLAY_ID,
    PINNED_OVERLAY_ID,
    ModelSnapshotOverlay,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay_load import (
    ModelSnapshotOverlayLoadRequest,
)
from tests.nodes.node_pr_landing_snapshot_effect.controller_inputs import (
    CONTROLLER_TICK,
    write_controller_state,
)
from tests.nodes.node_pr_landing_snapshot_effect.snapshot_inputs import overlay
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit


def _roots_overlay(tmp_path: Path) -> Path:
    node = tmp_path / "roots" / "node_pr_landing_snapshot_effect"
    node.mkdir(parents=True)
    (node / "overlay.yaml").write_text(
        (
            Path(runtime_snapshot.__file__).resolve().parent
            / "snapshot.overlay.example.yaml"
        ).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return tmp_path / "roots"


def test_a_broken_pinned_file_refuses_naming_the_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(_roots_overlay(tmp_path)))
    pinned = tmp_path / "cutover.yaml"
    pinned.write_text("backend: not-a-backend\n", encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(pinned))
    assert runtime_snapshot.main([]) == 3
    line = json.loads(capsys.readouterr().out)
    assert line["status"] == "overlay_refused"
    assert OVERLAY_FILE_ENV in line["detail"]


def test_control_without_the_pin_the_roots_overlay_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(_roots_overlay(tmp_path)))
    monkeypatch.delenv(OVERLAY_FILE_ENV, raising=False)
    runtime_snapshot.main([])
    line = json.loads(capsys.readouterr().out)
    assert OVERLAY_FILE_ENV not in str(line.get("detail", ""))


def _body(**changes: object) -> dict[str, object]:
    return {**overlay().model_dump(mode="json", exclude_unset=True), **changes}


def _declare_store(
    monkeypatch: pytest.MonkeyPatch, records: dict[str, dict[str, object]]
) -> None:
    store = InMemoryOverlayStore()
    for overlay_id, document in records.items():
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": overlay_id,
                    "document": document,
                    "loaded_at": "2026-12-29T00:00:00+00:00",
                }
            )
        )
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda _env, **_kw: store
    )


@pytest.mark.parametrize(
    ("pinned", "records", "expected"),
    [
        # pinned: the other instance's record is not read, the pinned file stands
        (True, {OVERLAY_ID: 11}, 33),
        # pinned: its own record replaces the file
        (True, {OVERLAY_ID: 11, PINNED_OVERLAY_ID: 22}, 22),
        # unpinned: the node's own record, never the pinned instance's
        (False, {OVERLAY_ID: 11, PINNED_OVERLAY_ID: 22}, 11),
        (False, {PINNED_OVERLAY_ID: 22}, 44),
    ],
)
def test_each_instance_asks_the_store_under_its_own_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pinned: bool,
    records: dict[str, int],
    expected: int,
) -> None:
    roots = _roots_overlay(tmp_path)
    (roots / OVERLAY_ID / "overlay.yaml").write_text(
        yaml.safe_dump(_body(pass_limit_seconds=44)), encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(roots))
    file = tmp_path / "cutover.yaml"
    file.write_text(yaml.safe_dump(_body(pass_limit_seconds=33)), encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(file) if pinned else " ")
    _declare_store(
        monkeypatch,
        {k: _body(pass_limit_seconds=v) for k, v in records.items()},
    )
    loaded = HandlerSnapshotOverlayLoad().handle(ModelSnapshotOverlayLoadRequest())
    assert loaded.pass_limit_seconds == expected


def test_the_contract_declares_the_pinned_instances_store_name() -> None:
    contract = yaml.safe_load(
        (Path(runtime_snapshot.__file__).parent / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert contract["overlay"]["id"] == OVERLAY_ID
    assert contract["overlay"]["pinned_id"] == PINNED_OVERLAY_ID


@pytest.mark.parametrize(
    ("finishes", "expected"),
    [(True, None), (False, "controller_tick_open")],
    ids=["finishes_inside_the_bound", "still_open_at_the_bound"],
)
def test_tick_open_bound_of_the_pinned_file_holds_beside_a_stored_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    finishes: bool,
    expected: str | None,
) -> None:
    """The record of the unpinned instance names no bound; the pinned file's bound is the one waited."""
    facts, ticks, decisions = write_controller_state(
        tmp_path, last_finished_tick=CONTROLLER_TICK - 1
    )
    watcher = tmp_path / "state.json"
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    watcher.write_text(json.dumps({"prs": {}, "last_tick": stamp}), encoding="utf-8")
    file = tmp_path / "cutover.yaml"
    file.write_text(
        yaml.safe_dump(
            _body(
                backend="redpanda",
                bootstrap_servers="broker.invalid:9092",
                facts_path=str(facts),
                watcher_state_path=str(watcher),
                watcher_max_age_seconds=900,
                owner="acme",
                record_journal=str(tmp_path / "records.jsonl"),
                emission_journal=str(tmp_path / "emissions.jsonl"),
                record_max_bytes=10_000_000,
                controller_facts_path=str(facts),
                controller_ticks_path=str(ticks),
                controller_decisions_path=str(decisions),
                controller_sidecar_path=str(tmp_path / "sidecar.json"),
                controller_max_age_seconds=10**10,
                controller_tail_bytes=65536,
                controller_tick_open_wait_seconds=2,
                controller_tick_open_poll_seconds=1,
                external_blocker_kinds=["upstream_open"],
                external_blocker_unbounded_kinds=["upstream_open"],
                external_gate_hours=1.0,
            )
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(file))
    _declare_store(monkeypatch, {OVERLAY_ID: _body()})
    real = runtime_snapshot.run_once
    passed: list[ModelSnapshotOverlay] = []

    def run(ov: ModelSnapshotOverlay) -> tuple[int, dict[str, object]]:
        passed.append(ov)
        return real(ov, publisher=InMemoryLandingSnapshotPublisher())

    monkeypatch.setattr(runtime_snapshot, "run_once", run)
    row = json.dumps({"ts": "2026-11-11T02:00:00Z", "tick": CONTROLLER_TICK})
    finish = threading.Timer(0.3, lambda: ticks.write_text(row + "\n", "utf-8"))
    if finishes:
        finish.start()
    try:
        runtime_snapshot.main([])
    finally:
        finish.cancel()
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert passed[0].controller_tick_open_wait_seconds == 2
    assert line.get("failure_reason") == expected, line


def _set_pinned_document(value: dict[str, object]) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": PINNED_OVERLAY_ID,
            "key": "document",
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_the_pinned_instances_record_can_be_written_whole() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_set_pinned_document(_body(pass_limit_seconds=22)))
    ((_, raw),) = bus.on(result.loaded_topic)
    assert json.loads(raw)["document"]["pass_limit_seconds"] == 22


async def test_a_partial_record_of_the_pinned_instance_is_refused() -> None:
    """A record replaces the file whole, so one that names only the limit is no overlay."""
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set_pinned_document({"pass_limit_seconds": 22}))
    assert bus.published == []
